"""
Production rules :
- lock at checkout by default
- omitted versions
- expected products (from the resource template), empty products, products kept from a version to the next
- products checksums in the published version
- dependencies queried both ways, overriding a deep dependency
- offline : add inputs from the local cache without the database
"""
import os
import shutil
import stat
import unittest
from unittest import mock

import utils
from pulse.api import Connection
import pulse.config as cfg
from pulse.exception import PulseError, PulseResourceLocked, PulseOfflineError, PulseMissingNode

project_name = "rules_test"
storage_name = "main_storage"


def write(path, content=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def read(path):
    with open(path) as f:
        return f.read()


class RulesTestCase(unittest.TestCase):
    def setUp(self):
        utils.reset_test_data()
        self.cnx = Connection(adapter="json_db", path=utils.json_db_path)
        self.cnx.add_repository(name=storage_name, adapter="file_storage",
                                path=utils.file_storage_path + "/" + storage_name)
        self.prj = self.cnx.create_project(
            project_name,
            utils.sandbox_work_path,
            default_repository=storage_name,
            product_user_root=utils.sandbox_products_path
        )

    def publish_textures(self, content="tex v1"):
        resource = self.prj.get_resource("anna-tex") or self.prj.create_resource("anna-tex")
        work = resource.get_work_area() or resource.checkout()
        write(os.path.join(work.directory, "tex.psd"), content)
        write(os.path.join(work.add_product("ld"), "diffuse.png"), content + " ld")
        write(os.path.join(work.add_product("hd"), "diffuse.png"), content + " hd")
        return work, work.publish()

    def publish_rig(self):
        rig = self.prj.create_resource("anna-rig").checkout()
        rig.add_input("anna-tex/ld", input_name="tex_ld")
        write(os.path.join(rig.directory, "anna_rig.blend"), "inputs/tex_ld/diffuse.png")
        write(os.path.join(rig.add_product("ld", inputs=["tex_ld"]), "rig.blend"), "inputs/tex_ld/diffuse.png")
        return rig, rig.publish()


class TestLock(RulesTestCase):
    def test_checkout_locks_and_trash_unlocks(self):
        resource = self.prj.create_resource("anna-mdl")
        work = resource.checkout()
        resource.db_read()
        self.assertTrue(resource.lock_state)
        self.assertEqual(resource.lock_user, self.cnx.user_name)
        work.trash(no_backup=True)
        resource.db_read()
        self.assertFalse(resource.lock_state)

    def test_checkout_of_a_resource_locked_by_someone_else(self):
        resource = self.prj.create_resource("anna-mdl")
        resource.set_lock(True, "joe")
        with self.assertRaises(PulseResourceLocked):
            resource.checkout()
        # a checkout without lock is possible, but the publish stays forbidden
        work = resource.checkout(lock=False)
        write(os.path.join(work.directory, "mdl.blend"))
        with self.assertRaises(PulseResourceLocked):
            work.publish()


class TestOmit(RulesTestCase):
    def test_omitted_version_is_skipped_by_last_but_stays_available(self):
        work, v1 = self.publish_textures("v1")
        _, v2 = self.publish_textures("v2")
        v2.set_omitted()
        self.assertEqual(self.prj.get_published_version("anna-tex/ld").version, 1)
        self.assertEqual(self.prj.get_published_version("anna-tex@2/ld").version, 2)

        # a new checkout starts from the last not omitted version, numbered after all versions
        self.prj.get_resource("anna-tex").get_work_area().trash(no_backup=True)
        work = self.prj.get_resource("anna-tex").checkout()
        self.assertEqual(work.version, 3)
        self.assertEqual(read(os.path.join(work.directory, "tex.psd")), "v1")

        v2.set_omitted(False)
        self.assertEqual(self.prj.get_published_version("anna-tex/ld").version, 2)


class TestProducts(RulesTestCase):
    def publish_rig_template(self, products):
        """a template with empty products : the new resources get empty products to fill"""
        template = self.prj.get_template("rig") or self.prj.create_template("rig")
        work = template.get_work_area() or template.checkout()
        for product in work.get_products(include_empty=True):
            work.remove_product(product)
        write(os.path.join(work.directory, "template.blend"), str(products))
        for product in products:
            work.add_product(product)
        return work.publish(allow_incomplete=True)

    def test_expected_products_come_from_the_template(self):
        self.publish_rig_template(["ld", "hd"])
        rig = self.prj.create_resource("anna-rig")
        self.assertEqual(rig.expected_products, ["hd", "ld"])
        # the first checkout gets the template empty products
        work = rig.checkout()
        self.assertEqual(work.get_products(include_empty=True), ["hd", "ld"])
        write(os.path.join(work.directory, "rig.blend"))
        write(os.path.join(work.get_product_path("ld"), "rig.blend"))
        with self.assertRaises(PulseError) as error:
            work.publish()
        self.assertIn("hd", str(error.exception))
        # a removed expected product is reported too
        work.remove_product("hd")
        with self.assertRaises(PulseError) as error:
            work.publish()
        self.assertIn("missing expected products : hd", str(error.exception))
        self.assertEqual(work.publish(allow_incomplete=True).version, 1)

    def test_new_template_version_applies_to_existing_resources(self):
        self.publish_rig_template(["ld"])
        rig = self.prj.create_resource("anna-rig")
        self.assertEqual(rig.expected_products, ["ld"])
        self.publish_rig_template(["ld", "hd"])
        self.assertEqual(self.prj.get_resource("anna-rig").expected_products, ["hd", "ld"])

    def test_resource_with_its_own_template(self):
        self.publish_rig_template(["ld", "hd"])
        prop_template = self.prj.create_resource("_template-proprig")
        work = prop_template.checkout()
        write(os.path.join(work.directory, "template.blend"))
        work.add_product("main")
        work.publish(allow_incomplete=True)
        chair = self.prj.create_resource("chair-rig", source_resource=prop_template)
        self.assertEqual(chair.expected_products, ["main"])

    def test_no_template_no_expected_product(self):
        self.assertEqual(self.prj.create_resource("anna-rig").expected_products, [])

    def test_empty_product_is_an_error(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"))
        write(os.path.join(work.add_product("abc"), "mdl.abc"))
        work.add_product("ld")    # the export failed
        with self.assertRaises(PulseError) as error:
            work.publish()
        self.assertIn("ld", str(error.exception))
        self.assertIn("abc", work.publish(allow_incomplete=True).products)

    def test_products_are_emptied_at_publish(self):
        self.publish_textures()
        rig, rig_v1 = self.publish_rig()
        self.assertEqual(rig.get_products(include_empty=True), ["ld"])   # only the inputs declaration is left
        self.assertEqual(rig.get_products(), [])
        # nothing changed since the publish
        self.assertFalse(rig.status())
        with self.assertRaises(PulseError):
            rig.publish()

    def test_products_kept_and_unchanged(self):
        self.publish_textures()
        rig = self.prj.create_resource("anna-rig").checkout()
        rig.add_input("anna-tex/ld", input_name="tex_ld")
        write(os.path.join(rig.directory, "anna_rig.blend"), "v1")
        write(os.path.join(rig.add_product("ld", inputs=["tex_ld"]), "rig.blend"), "inputs/tex_ld/diffuse.png")
        rig.publish(keep_products=True)
        kept = os.path.join(rig.get_product_path("ld"), "rig.blend")
        self.assertEqual(read(kept), "inputs/tex_ld/diffuse.png")
        self.assertTrue(os.stat(kept).st_mode & stat.S_IWUSR)
        # the inputs links are rebuilt, not copied
        self.assertEqual(read(os.path.join(rig.get_product_path("ld"), cfg.work_input_dir, "tex_ld", "diffuse.png")),
                         "tex v1 ld")
        self.assertFalse(rig.status())

        # a work change only : the kept product is identical to the previous version, it's an error
        write(os.path.join(rig.directory, "anna_rig.blend"), "edited")
        with self.assertRaises(PulseError) as error:
            rig.publish()
        self.assertIn("products identical to the previous version : ld", str(error.exception))

        # unless it's on purpose : the product keeps the version it comes from
        rig_v2 = rig.publish(allow_unchanged_products=True)
        self.assertEqual(rig_v2.unchanged_products, ["ld"])
        self.assertEqual(rig_v2.products_origin, {"ld": 1})

    def test_restore_products_after_a_publish(self):
        """the artist changes his mind after a publish which emptied the products"""
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"), "1")
        write(os.path.join(work.add_product("abc"), "mdl.abc"), "abc v1")
        write(os.path.join(work.add_product("ld"), "mdl.abc"), "ld v1")
        work.publish()
        self.assertEqual(work.restore_products(["ld"]), ["ld"])
        self.assertEqual(read(os.path.join(work.get_product_path("ld"), "mdl.abc")), "ld v1")
        self.assertFalse(os.path.exists(work.get_product_path("abc")))
        # only the abc product is exported again
        write(os.path.join(work.add_product("abc"), "mdl.abc"), "abc v2")
        v2 = work.publish(allow_unchanged_products=True)
        self.assertEqual(v2.products_origin, {"abc": 2, "ld": 1})
        # all the products by default
        self.assertEqual(sorted(work.restore_products()), ["abc", "ld"])
        with self.assertRaises(PulseError):
            work.restore_products(["hd"])

    def test_product_with_new_inputs_is_a_change(self):
        """the rig is exported again with the same bytes, but it now uses the textures v2 through inputs/"""
        self.publish_textures("tex v1")
        rig, rig_v1 = self.publish_rig()
        self.publish_textures("tex v2")
        rig.update_input("tex_ld")
        write(os.path.join(rig.directory, "anna_rig.blend"), "new textures")
        write(os.path.join(rig.get_product_path("ld"), "rig.blend"), "inputs/tex_ld/diffuse.png")
        rig_v2 = rig.publish()
        self.assertEqual(rig_v2.unchanged_products, [])
        self.assertEqual(rig_v2.products_origin, {"ld": 2})

    def test_unchanged_product_origin_goes_back_to_the_real_origin(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"), "1")
        write(os.path.join(work.add_product("abc"), "mdl.abc"))
        work.publish(keep_products=True)
        for content in ("2", "3"):
            write(os.path.join(work.directory, "mdl.blend"), content)
            v = work.publish(allow_unchanged_products=True, keep_products=True)
        self.assertEqual(v.version, 3)
        self.assertEqual(self.prj.get_published_version("anna-mdl@3").products_origin, {"abc": 1})

    def test_partially_modified_product_is_a_change(self):
        """overwriting one image of a sequence is a change of the product"""
        work = self.prj.create_resource("sh010-comp").checkout()
        write(os.path.join(work.directory, "comp.nk"))
        for frame in range(1001, 1004):
            write(os.path.join(work.add_product("exr"), "comp.%d.exr" % frame), "v1")
        work.publish()
        write(os.path.join(work.get_product_path("exr"), "comp.1002.exr"), "v2 fixed")
        self.assertEqual(work.publish().products_origin, {"exr": 2})

    def test_products_not_kept_on_demand(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"))
        write(os.path.join(work.add_product("abc"), "mdl.abc"))
        work.publish(keep_products=False)
        self.assertEqual(work.get_products(include_empty=True), [])

    def test_products_checksums_are_published(self):
        _, tex_v1 = self.publish_textures()
        self.assertEqual(sorted(tex_v1.product_files), ["/hd/diffuse.png", "/ld/diffuse.png"])
        self.assertTrue(all(data["checksum"] for data in tex_v1.product_files.values()))
        stored = self.prj.get_published_version("anna-tex@1")
        self.assertEqual(stored.product_files, tex_v1.product_files)


class TestTemplateContent(RulesTestCase):
    """templates with real files : resources start with content, named with the naming tokens"""

    def publish_template(self, extra_files=()):
        template = self.prj.get_template("rig") or self.prj.create_template("rig")
        work = template.get_work_area() or template.checkout()
        write(os.path.join(work.directory, "__entity___rig.blend"), "template scene")
        ld = work.add_product("ld")
        write(os.path.join(ld, "__entity___rig.blend"), "placeholder rig")
        write(os.path.join(ld, "textures", "__entity___diffuse.png"), "placeholder texture")
        for relative_path in extra_files:
            write(os.path.join(ld, relative_path), "placeholder")
        return work.publish(allow_template_content=True)

    def checkout_anna_rig(self):
        return (self.prj.get_resource("anna-rig") or self.prj.create_resource("anna-rig")).checkout()

    def test_naming_tokens_at_first_checkout(self):
        self.publish_template()
        work = self.checkout_anna_rig()
        self.assertEqual(read(os.path.join(work.directory, "anna_rig.blend")), "template scene")
        ld = work.get_product_path("ld")
        self.assertEqual(read(os.path.join(ld, "anna_rig.blend")), "placeholder rig")
        self.assertEqual(read(os.path.join(ld, "textures", "anna_diffuse.png")), "placeholder texture")
        self.assertEqual(sorted(work.resource.get_template_files()), ["/ld/anna_rig.blend",
                                                                      "/ld/textures/anna_diffuse.png"])

    def test_version_0_is_created_from_the_template(self):
        self.publish_template()
        rig = self.prj.create_resource("anna-rig")
        v0 = self.prj.get_published_version("anna-rig@0")
        self.assertEqual(v0.from_template, "_template-rig@1")
        self.assertEqual(sorted(v0.product_files), ["/ld/anna_rig.blend", "/ld/textures/anna_diffuse.png"])
        self.assertEqual(v0.products_origin, {"ld": 0})
        # the animation can take the placeholder rig right away
        anim = self.prj.create_resource("sh010-anim").checkout()
        anim.add_input("anna-rig/ld")
        self.assertEqual(anim.get_inputs(), {"anna-rig/ld": "anna-rig@0/ld"})
        self.assertEqual(read(os.path.join(anim.input_directory, "anna-rig~ld", "anna_rig.blend")), "placeholder rig")
        # the first checkout starts from the version 0, as version 1
        work = rig.checkout()
        self.assertEqual(work.version, 1)
        self.assertEqual(read(os.path.join(work.directory, "anna_rig.blend")), "template scene")

    def test_no_version_0_without_template_or_on_demand(self):
        self.assertIsNone(self.prj.create_resource("anna-mdl").get_last_version())
        self.publish_template()
        self.assertIsNone(self.prj.create_resource("bob-rig", publish_template=False).get_last_version())

    def test_template_content_is_not_published_by_mistake(self):
        self.publish_template()
        work = self.checkout_anna_rig()
        with self.assertRaises(PulseError):
            work.publish()       # no change since the version 0
        write(os.path.join(work.directory, "anna_rig.blend"), "anna scene")
        with self.assertRaises(PulseError) as error:
            work.publish()
        self.assertIn("/ld/anna_rig.blend", str(error.exception))
        self.assertIn("/ld/textures/anna_diffuse.png", str(error.exception))

        # only the rig is done : the texture is still the template one
        write(os.path.join(work.get_product_path("ld"), "anna_rig.blend"), "anna rig")
        with self.assertRaises(PulseError) as error:
            work.publish()
        self.assertNotIn("anna_rig.blend", str(error.exception))
        self.assertIn("anna_diffuse.png", str(error.exception))

        write(os.path.join(work.get_product_path("ld"), "textures", "anna_diffuse.png"), "anna texture")
        self.assertEqual(work.publish().version, 1)

    def test_missing_expected_file(self):
        self.publish_template()
        work = self.checkout_anna_rig()
        ld = work.get_product_path("ld")
        write(os.path.join(ld, "anna_rig.blend"), "anna rig")
        os.remove(os.path.join(ld, "textures", "anna_diffuse.png"))
        with self.assertRaises(PulseError) as error:
            work.publish()
        self.assertIn("missing expected files : /ld/textures/anna_diffuse.png", str(error.exception))
        self.assertEqual(work.publish(allow_incomplete=True).version, 1)

    def test_new_template_file_applies_to_existing_resources(self):
        self.publish_template()
        work = self.checkout_anna_rig()
        ld = work.get_product_path("ld")
        write(os.path.join(ld, "anna_rig.blend"), "anna rig")
        write(os.path.join(ld, "textures", "anna_diffuse.png"), "anna texture")
        work.publish()
        self.publish_template(extra_files=["textures/__entity___normal.png"])
        write(os.path.join(work.get_product_path("ld"), "anna_rig.blend"), "anna rig v2")
        with self.assertRaises(PulseError) as error:
            work.publish()
        self.assertIn("/ld/textures/anna_normal.png", str(error.exception))

    def test_source_resource_which_is_not_a_template(self):
        """a resource created from another resource only gets its work files, the type template stays"""
        self.publish_template()
        source = self.prj.create_resource("bob-rig")
        source_work = source.checkout(restore_products="none")
        write(os.path.join(source_work.directory, "bob.blend"))
        write(os.path.join(source_work.add_product("main"), "bob.abc"))
        source_work.publish(allow_incomplete=True)
        chair = self.prj.create_resource("chair-rig", source_resource=source)
        self.assertEqual(chair.get_template().uri, "_template-rig")
        self.assertEqual(chair.expected_products, ["ld"])


class TestDependencies(RulesTestCase):
    def test_dependencies_both_ways(self):
        tex_work, tex_v1 = self.publish_textures()
        rig, rig_v1 = self.publish_rig()
        anim = self.prj.create_resource("sh010-anim").checkout()
        anim.add_input("anna-rig/ld")
        write(os.path.join(anim.directory, "anim.blend"))
        write(os.path.join(anim.add_product(), "anim.usd"))
        anim_v1 = anim.publish()

        # what the rig uses
        self.assertEqual(self.prj.get_published_version("anna-rig@1").get_dependencies(), [
            {"uri": "anna-tex@1/ld", "input_name": "tex_ld", "product": "work"},
            {"uri": "anna-tex@1/ld", "input_name": "tex_ld", "product": "ld"},
        ])
        # who uses the textures
        consumers = self.prj.get_published_version("anna-tex@1").get_consumers()
        self.assertEqual(sorted(c["uri"] for c in consumers), ["anna-rig@1/ld", "anna-rig@1/work"])
        self.assertEqual(self.prj.get_published_version("anna-tex@1").get_consumers(product="hd"), [])
        # and through the rig, the anim : the impact of a texture change
        impacted = self.prj.get_published_version("anna-tex@1").get_consumers(recursive=True)
        self.assertIn("sh010-anim@1/work", [c["uri"] for c in impacted])

    def test_override_a_deep_dependency(self):
        """the lighting takes the rig v1 (built with textures v1) and overrides the textures with v2"""
        tex_work, tex_v1 = self.publish_textures("tex v1")
        self.publish_rig()
        self.publish_textures("tex v2")
        lighting = self.prj.create_resource("sh010-lighting").checkout()
        lighting.add_input("anna-rig/ld")
        lighting.add_input("anna-tex/ld", input_name="tex_override")
        write(os.path.join(lighting.directory, "lighting.blend"))
        lighting.publish()

        self.assertEqual(lighting.get_inputs(), {"anna-rig/ld": "anna-rig@1/ld", "tex_override": "anna-tex@2/ld"})
        tex_v2_consumers = self.prj.get_published_version("anna-tex@2").get_consumers()
        self.assertEqual([c["uri"] for c in tex_v2_consumers], ["sh010-lighting@1/work"])
        # the rig v1 still sees its own textures
        rig_texture = os.path.join(lighting.input_directory, "anna-rig~ld", cfg.work_input_dir, "tex_ld",
                                   "diffuse.png")
        self.assertEqual(read(rig_texture), "tex v1 ld")

    def test_interrupted_publish_leaves_no_consumer(self):
        self.publish_textures()
        rig = self.prj.create_resource("anna-rig").checkout()
        rig.add_input("anna-tex/ld")
        write(os.path.join(rig.directory, "rig.blend"))
        with mock.patch.object(self.cnx.db, "create", side_effect=self._fail_on_published_version(self.cnx.db.create)):
            with self.assertRaises(IOError):
                rig.publish()
        self.assertEqual(self.prj.get_published_version("anna-tex@1").get_consumers(), [])
        # and the retry works
        rig.publish()
        self.assertEqual(len(self.prj.get_published_version("anna-tex@1").get_consumers()), 1)

    @staticmethod
    def _fail_on_published_version(original_create):
        def create(project, entity_type, uri, data):
            if entity_type == "PublishedVersion":
                raise IOError("database lost")
            return original_create(project, entity_type, uri, data)
        return create


class TestOffline(RulesTestCase):
    def setUp(self):
        RulesTestCase.setUp(self)
        self.publish_textures()
        self.publish_rig()
        self.prj.create_resource("sh010-anim").checkout()
        # the database is not reachable anymore
        shutil.move(utils.json_db_path, utils.json_db_path + "_unreachable")
        self.offline_cnx = Connection(adapter="json_db", path=utils.json_db_path, offline=True)
        self.offline_prj = self.offline_cnx.get_project(project_name)

    def tearDown(self):
        shutil.move(utils.json_db_path + "_unreachable", utils.json_db_path)

    def anim(self):
        return self.offline_prj.get_resource("sh010-anim").get_work_area()

    def test_add_input_from_the_cache_without_database(self):
        anim = self.anim()
        anim.add_input("anna-rig@1/ld")
        rig_file = os.path.join(anim.input_directory, "anna-rig~ld", "rig.blend")
        self.assertEqual(read(os.path.join(os.path.dirname(rig_file), read(rig_file))), "tex v1 ld")
        self.assertEqual(anim.get_inputs(), {"anna-rig/ld": "anna-rig@1/ld"})

    def test_last_version_offline_is_the_last_local_one(self):
        anim = self.anim()
        anim.add_input("anna-tex/hd")
        self.assertEqual(anim.get_inputs(), {"anna-tex/hd": "anna-tex@1/hd"})

    def test_input_missing_from_the_cache(self):
        anim = self.anim()
        with self.assertRaises(PulseMissingNode):
            anim.add_input("anna-mdl@1")
        self.assertEqual(anim.get_inputs(), {})

    def test_remove_input_offline(self):
        anim = self.anim()
        anim.add_input("anna-rig@1/ld")
        anim.remove_input("anna-rig/ld")
        self.assertEqual(anim.get_inputs(), {})

    def test_publish_needs_the_database(self):
        anim = self.anim()
        write(os.path.join(anim.directory, "anim.blend"))
        with self.assertRaises(PulseOfflineError):
            anim.publish()

    def test_project_never_opened_online(self):
        with self.assertRaises(PulseError):
            self.offline_cnx.get_project("unknown_project")


if __name__ == '__main__':
    unittest.main()
