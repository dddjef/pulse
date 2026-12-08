"""
Tests of the products model :
- a version products directory only contains products (main by default)
- each product can declare which work inputs it uses, linked in {product}/inputs/
- those links are rebuilt from the database on download, inputs are downloaded transitively
- the relative paths written in a product (inputs/<name>/...) stay valid for its consumers
"""
import os
import unittest

import utils
from pulse.api import Connection
import pulse.config as cfg
from pulse.exception import PulseError

project_name = "products_test"
storage_name = "main_storage"


def write(path, content=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def read(path):
    with open(path) as f:
        return f.read()


class ProductsTestCase(unittest.TestCase):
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
        # textures : two products, ld and hd
        tex_work = self.prj.create_resource("anna-tex").checkout()
        write(os.path.join(tex_work.directory, "tex.psd"))
        write(os.path.join(tex_work.add_product("ld"), "diffuse.png"), "tex ld v1")
        write(os.path.join(tex_work.add_product("hd"), "diffuse.png"), "tex hd v1")
        self.tex_v1 = tex_work.publish()
        self.tex_work = tex_work

    def other_machine(self, name):
        """a project instance with its own local roots : an empty local cache, like another computer"""
        prj = self.cnx.get_project(project_name)
        prj.set_local_roots(utils.sandbox_work_path + "_" + name, utils.sandbox_products_path + "_" + name)
        prj.initialize_sandbox()
        return prj

    def publish_rig_ld(self):
        """the rigger imports the ld texture and publishes a ld rig using it"""
        rig_work = self.prj.create_resource("anna-rig").checkout()
        rig_work.add_input("anna-tex/ld", input_name="tex_ld")
        # the work file and the exported rig reference the texture through inputs/, without "../"
        write(os.path.join(rig_work.directory, "anna_rig.blend"), "_inputs/tex_ld/diffuse.png")
        write(os.path.join(rig_work.add_product("ld", inputs=["tex_ld"]), "rig.blend"), "_inputs/tex_ld/diffuse.png")
        return rig_work, rig_work.publish("rig ld")


class TestStructure(ProductsTestCase):
    def test_file_at_products_root_is_refused(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"))
        write(os.path.join(work.output_directory, "mdl.abc"))
        with self.assertRaises(PulseError):
            work.publish()

    def test_inputs_is_a_reserved_product_name(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"))
        write(os.path.join(work.output_directory, cfg.work_input_dir, "mdl.abc"))
        with self.assertRaises(PulseError):
            work.publish()
        with self.assertRaises(PulseError):
            work.set_product_inputs(cfg.work_input_dir, [])

    def test_uri_without_product_targets_main(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"))
        write(os.path.join(work.add_product(), "mdl.abc"))
        work.publish()
        consumer = self.prj.create_resource("anna-rig").checkout()
        consumer.add_input("anna-mdl")
        # default input name : no version, no product when it's main
        self.assertEqual(consumer.get_inputs(), {"anna-mdl": "anna-mdl@1/main"})
        self.assertTrue(os.path.exists(os.path.join(consumer.input_directory, "anna-mdl", "mdl.abc")))

    def test_input_links_target_the_product_root(self):
        work = self.prj.create_resource("anna-rig").checkout()
        work.add_input("anna-tex/ld")
        link = os.path.join(work.input_directory, "anna-tex~ld")
        self.assertEqual(os.path.realpath(link), os.path.realpath(os.path.join(self.tex_v1.product_directory, "ld")))
        with self.assertRaises(PulseError):
            work.add_input("anna-tex/ld/sub")


class TestDeclarations(ProductsTestCase):
    def test_products_have_no_input_by_default(self):
        anim_work = self.prj.create_resource("sh010-anim").checkout()
        anim_work.add_input("anna-tex/hd", input_name="tex_hd")
        write(os.path.join(anim_work.directory, "anim.blend"))
        write(os.path.join(anim_work.add_product("main"), "anim.usd"))
        anim_v1 = anim_work.publish()
        self.assertEqual(anim_v1.products_inputs, {})
        self.assertFalse(os.path.exists(os.path.join(anim_v1.product_directory, "main", cfg.work_input_dir)))

    def test_declared_inputs_must_be_work_inputs(self):
        work = self.prj.create_resource("anna-rig").checkout()
        with self.assertRaises(PulseError):
            work.set_product_inputs("ld", ["tex_ld"])

    def test_declaration_links_inputs_in_the_work_product(self):
        work = self.prj.create_resource("anna-rig").checkout()
        work.add_input("anna-tex/ld", input_name="tex_ld")
        work.set_product_inputs("ld", ["tex_ld"])
        linked_texture = os.path.join(work.output_directory, "ld", cfg.work_input_dir, "tex_ld", "diffuse.png")
        self.assertEqual(read(linked_texture), "tex ld v1")
        # removing the declaration removes the links
        work.set_product_inputs("ld", [])
        self.assertFalse(os.path.exists(os.path.join(work.output_directory, "ld")))

    def test_declaration_change_is_a_work_change(self):
        rig_work, rig_v1 = self.publish_rig_ld()
        self.assertEqual(rig_work.status(), {"product-/ld/rig.blend": "removed"})
        rig_work.set_product_inputs("ld", [])
        self.assertIn("/" + cfg.product_inputs_filename, rig_work.status())

    def test_removing_an_input_removes_it_from_declarations(self):
        work = self.prj.create_resource("anna-rig").checkout()
        work.add_input("anna-tex/ld", input_name="tex_ld")
        work.add_input("anna-tex/hd", input_name="tex_hd")
        work.set_product_inputs("ld", ["tex_ld", "tex_hd"])
        work.remove_input("tex_hd")
        self.assertEqual(work.get_product_inputs(), {"ld": ["tex_ld"]})
        self.assertFalse(os.path.lexists(os.path.join(work.output_directory, "ld", cfg.work_input_dir, "tex_hd")))


class TestPublishAndConsume(ProductsTestCase):
    def test_publish_records_frozen_inputs_and_uploads_no_link(self):
        rig_work, rig_v1 = self.publish_rig_ld()
        self.assertEqual(rig_v1.products_inputs, {"ld": {"tex_ld": "anna-tex@1/ld"}})
        repository_products = os.path.join(utils.file_storage_path, storage_name, project_name, "anna-rig", "1",
                                           "products")
        self.assertEqual(sorted(os.listdir(os.path.join(repository_products, "ld"))), ["rig.blend"])
        # the published local version keeps its links
        texture = os.path.join(rig_v1.product_directory, "ld", cfg.work_input_dir, "tex_ld", "diffuse.png")
        self.assertEqual(read(texture), "tex ld v1")

    def test_next_version_keeps_the_declarations(self):
        rig_work, rig_v1 = self.publish_rig_ld()
        self.assertEqual(rig_work.version, 2)
        texture = os.path.join(rig_work.output_directory, "ld", cfg.work_input_dir, "tex_ld", "diffuse.png")
        self.assertEqual(read(texture), "tex ld v1")

    def test_consumer_on_another_machine_gets_only_what_is_needed(self):
        self.publish_rig_ld()
        prj_b = self.other_machine("animator")
        anim_work = prj_b.create_resource("sh010-anim").checkout()
        anim_work.add_input("anna-rig/ld")

        # the path written in the rig, relative to the rig file, reaches the ld texture
        rig_file = os.path.join(anim_work.input_directory, "anna-rig~ld", "rig.blend")
        texture = os.path.join(os.path.dirname(rig_file), read(rig_file))
        self.assertEqual(read(texture), "tex ld v1")

        # the product directory structure is rebuilt without nesting the product in itself
        self.assertEqual(sorted(os.listdir(os.path.join(prj_b.get_published_version("anna-rig@1").product_directory,
                                                        "ld"))), [cfg.work_input_dir, "rig.blend"])
        tex_ld_b = os.path.join(prj_b.get_published_version("anna-tex@1").product_directory, "ld")
        self.assertEqual(sorted(os.listdir(tex_ld_b)), ["diffuse.png"])

        # only the needed products are in the animator cache : no hd texture
        tex_v1_b = prj_b.get_published_version("anna-tex@1")
        self.assertTrue(tex_v1_b.is_local("ld"))
        self.assertFalse(tex_v1_b.is_local("hd"))

    def test_updated_input_follows_in_products_and_published_rig_stays_frozen(self):
        rig_work, rig_v1 = self.publish_rig_ld()
        # the surfacing publishes new textures
        write(os.path.join(self.tex_work.add_product("ld"), "diffuse.png"), "tex ld v2")
        tex_v2 = self.tex_work.publish()   # hd is not generated again
        self.assertEqual(tex_v2.version, 2)

        rig_work.update_input("tex_ld")
        work_texture = os.path.join(rig_work.output_directory, "ld", cfg.work_input_dir, "tex_ld", "diffuse.png")
        self.assertEqual(read(work_texture), "tex ld v2")
        published_texture = os.path.join(rig_v1.product_directory, "ld", cfg.work_input_dir, "tex_ld", "diffuse.png")
        self.assertEqual(read(published_texture), "tex ld v1")

        # a new version starts with empty products : the publisher exports the rig again, and the
        # consumer gets the new textures
        write(os.path.join(rig_work.get_product_path("ld"), "rig.blend"), "_inputs/tex_ld/diffuse.png")
        rig_v2 = rig_work.publish("new textures")
        self.assertEqual(rig_v2.products_inputs, {"ld": {"tex_ld": "anna-tex@2/ld"}})
        prj_b = self.other_machine("animator")
        anim_work = prj_b.create_resource("sh010-anim").checkout()
        anim_work.add_input("anna-rig/ld")
        rig_file = os.path.join(anim_work.input_directory, "anna-rig~ld", "rig.blend")
        self.assertEqual(read(os.path.join(os.path.dirname(rig_file), read(rig_file))), "tex ld v2")

    def test_checkout_restores_declarations_and_links(self):
        rig_work, rig_v1 = self.publish_rig_ld()
        prj_b = self.other_machine("rigger2")
        rig_work_b = prj_b.get_resource("anna-rig").checkout()
        self.assertEqual(rig_work_b.get_product_inputs(), {"ld": ["tex_ld"]})
        texture = os.path.join(rig_work_b.output_directory, "ld", cfg.work_input_dir, "tex_ld", "diffuse.png")
        self.assertEqual(read(texture), "tex ld v1")

    def test_purge_is_transitive(self):
        self.publish_rig_ld()
        prj_b = self.other_machine("animator")
        anim_work = prj_b.create_resource("sh010-anim").checkout()
        anim_work.add_input("anna-rig/ld")
        rig_v1_b = prj_b.get_published_version("anna-rig@1")
        tex_v1_b = prj_b.get_published_version("anna-tex@1")

        # the texture is used by the rig : not purged while the rig is used
        self.assertEqual(prj_b.purge_unused_local_products(), [])
        anim_work.remove_input("anna-rig/ld")
        purged = prj_b.purge_unused_local_products()
        self.assertEqual(sorted(purged), ["anna-rig@1", "anna-tex@1"])
        self.assertFalse(os.path.exists(rig_v1_b.product_directory))
        self.assertFalse(os.path.exists(tex_v1_b.product_directory))


class TestProductsApi(ProductsTestCase):
    def test_add_product_creates_the_directory_and_is_idempotent(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        path = work.add_product()
        self.assertEqual(os.path.realpath(path),
                         os.path.realpath(os.path.join(work.output_directory, cfg.default_product)))
        self.assertTrue(os.path.isdir(path))
        write(os.path.join(path, "mdl.abc"))
        self.assertEqual(work.add_product(), path)
        self.assertTrue(os.path.exists(os.path.join(path, "mdl.abc")))

    def test_add_product_refuses_reserved_and_invalid_names(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        for name in (cfg.work_product, cfg.work_input_dir, "_preview", "a/b", ".."):
            with self.assertRaises(PulseError):
                work.add_product(name)

    def test_names_starting_with_underscore_belong_to_pulse(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"))
        write(os.path.join(work.output_directory, "_preview", "mdl.abc"))
        with self.assertRaises(PulseError):
            work.publish()

    def test_input_name_can_start_with_underscore(self):
        # the rule applies to product names and the inputs directory, not to the entries inside it
        work = self.prj.create_resource("anna-rig").checkout()
        work.add_input("anna-tex/ld", input_name="_tex_ld")
        self.assertEqual(read(os.path.join(work.input_directory, "_tex_ld", "diffuse.png")), "tex ld v1")

    def test_add_product_with_inputs(self):
        work = self.prj.create_resource("anna-rig").checkout()
        work.add_input("anna-tex/ld", input_name="tex_ld")
        path = work.add_product("ld", inputs=["tex_ld"])
        self.assertEqual(work.get_product_inputs(), {"ld": ["tex_ld"]})
        self.assertEqual(read(os.path.join(path, cfg.work_input_dir, "tex_ld", "diffuse.png")), "tex ld v1")

    def test_product_paths(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        self.assertEqual(work.get_product_path("ld"), os.path.join(work.product_directory, "ld"))
        self.assertFalse(os.path.exists(work.get_product_path("ld")))
        # the work product is the work area itself
        self.assertEqual(work.get_product_path(cfg.work_product), work.directory)

    def test_get_products(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.add_product("abc"), "mdl.abc"))
        work.add_product("ld")
        self.assertEqual(work.get_products(), ["abc"])
        self.assertEqual(work.get_products(include_empty=True), ["abc", "ld"])

    def test_remove_product(self):
        work = self.prj.create_resource("anna-rig").checkout()
        work.add_input("anna-tex/ld", input_name="tex_ld")
        write(os.path.join(work.add_product("ld", inputs=["tex_ld"]), "rig.blend"))
        work.remove_product("ld")
        self.assertFalse(os.path.exists(work.get_product_path("ld")))
        self.assertEqual(work.get_product_inputs(), {})
        # the texture product in the cache is untouched
        self.assertEqual(read(os.path.join(self.tex_v1.product_directory, "ld", "diffuse.png")), "tex ld v1")

    def test_hand_made_product_directory_still_works(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"))
        write(os.path.join(work.output_directory, "abc", "mdl.abc"))
        self.assertEqual(work.get_products(), ["abc"])
        self.assertIn("abc", work.publish().products)


if __name__ == '__main__':
    unittest.main()
