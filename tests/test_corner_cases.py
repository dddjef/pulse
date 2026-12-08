"""
Corner cases of the products and inputs design
"""
import os
import shutil
import stat
import unittest

import utils
from pulse.api import Connection
import pulse.config as cfg
from pulse.exception import PulseError

project_name = "corner_test"
storage_name = "main_storage"


def write(path, content=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def is_read_only(path):
    return not os.stat(path).st_mode & stat.S_IWUSR


class CornerCasesTestCase(unittest.TestCase):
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
        tex_work = self.prj.create_resource("anna-tex").checkout()
        write(os.path.join(tex_work.directory, "tex.psd"))
        write(os.path.join(tex_work.add_product("ld"), "diffuse.png"))
        write(os.path.join(tex_work.add_product("hd"), "diffuse.png"))
        self.tex_v1 = tex_work.publish()
        tex_work.trash(no_backup=True)


class TestNameCollisions(CornerCasesTestCase):
    """case insensitive file systems (windows, macos) would merge these names in one directory"""

    def test_products_differing_only_by_case(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        work.add_product("ld")
        with self.assertRaises(PulseError):
            work.add_product("LD")

    def test_hand_made_products_differing_only_by_case_are_refused_at_publish(self):
        if os.path.exists(os.path.join(utils.test_data_output_path, "CASE_TEST")):
            return
        os.makedirs(os.path.join(utils.test_data_output_path, "case_test"))
        case_insensitive = os.path.exists(os.path.join(utils.test_data_output_path, "CASE_TEST"))
        if case_insensitive:
            self.skipTest("the file system can't hold both names")
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"))
        write(os.path.join(work.output_directory, "ld", "a.abc"))
        write(os.path.join(work.output_directory, "LD", "a.abc"))
        with self.assertRaises(PulseError):
            work.publish()

    def test_input_names_sharing_a_directory(self):
        work = self.prj.create_resource("anna-rig").checkout()
        work.add_input("anna-tex/ld")                      # directory anna-tex~ld
        with self.assertRaises(PulseError):
            work.add_input("anna-tex/hd", input_name="anna-tex~ld")
        with self.assertRaises(PulseError):
            work.add_input("anna-tex/hd", input_name="ANNA-tex/LD")
        self.assertEqual(work.get_inputs(), {"anna-tex/ld": "anna-tex@1/ld"})


class TestCache(CornerCasesTestCase):
    def test_work_area_deleted_by_hand_doesnt_keep_products_forever(self):
        work = self.prj.create_resource("sh010-anim").checkout()
        work.add_input("anna-tex/ld")
        tex_v1 = self.prj.get_published_version("anna-tex@1")
        shutil.rmtree(work.directory)          # deleted without trash
        self.assertIn("anna-tex@1", self.prj.purge_unused_local_products())
        self.assertFalse(os.path.exists(tex_v1.product_directory))

    def test_purge_removes_the_empty_resource_directory(self):
        self.assertEqual(self.prj.purge_unused_local_products(), ["anna-tex@1"])
        self.assertFalse(os.path.exists(os.path.join(utils.sandbox_products_path, project_name, "anna-tex")))

    def test_partial_cache_is_completed(self):
        anim = self.prj.create_resource("sh010-anim").checkout()
        anim.add_input("anna-tex/ld")
        light = self.prj.create_resource("sh010-light").checkout()
        light.add_input("anna-tex/hd")
        tex_v1 = self.prj.get_published_version("anna-tex@1")
        self.assertTrue(tex_v1.is_local("ld") and tex_v1.is_local("hd"))

    def test_removing_a_product_from_cache_doesnt_unlock_its_inputs(self):
        """the walk which unlocks the removed product files must not go through its inputs links"""
        rig = self.prj.create_resource("anna-rig").checkout()
        rig.add_input("anna-tex/ld", input_name="tex_ld")
        write(os.path.join(rig.directory, "rig.blend"))
        write(os.path.join(rig.add_product("ld", inputs=["tex_ld"]), "rig.blend"))
        rig.publish()
        rig.trash(no_backup=True)
        texture = os.path.join(self.prj.get_published_version("anna-tex@1").product_directory, "ld", "diffuse.png")
        self.assertTrue(is_read_only(texture))
        anim = self.prj.create_resource("sh010-anim").checkout()
        anim.add_input("anna-tex/ld")              # keeps the texture in the cache
        self.assertEqual(self.prj.purge_unused_local_products(), ["anna-rig@1"])
        self.assertTrue(is_read_only(texture))


class TestInputs(CornerCasesTestCase):
    def test_live_work_input_blocks_publish(self):
        rig = self.prj.create_resource("anna-rig").checkout()
        write(os.path.join(rig.directory, "rig.blend"))
        look = self.prj.create_resource("anna-look").checkout()
        write(os.path.join(look.directory, "look.blend"))
        look.add_input("anna-rig/_work", consider_work_area=True)
        with self.assertRaises(PulseError):
            look.publish()

    def test_previous_version_of_itself_as_input(self):
        rig = self.prj.create_resource("anna-rig").checkout()
        write(os.path.join(rig.directory, "rig.blend"))
        write(os.path.join(rig.add_product(), "rig.abc"), "v1")
        rig.publish()
        rig.add_input("anna-rig@1/main", input_name="previous")
        write(os.path.join(rig.add_product(), "rig.abc"), "v2")
        self.assertEqual(rig.publish().work_inputs, {"previous": "anna-rig@1/main"})


if __name__ == '__main__':
    unittest.main()
