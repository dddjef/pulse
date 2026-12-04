"""
Tests of the work as a representation :
- a published work can be an input (resource@version/work), with its inputs rebuilt transitively
- "last" is resolved per representation
- a master and its shots : the shot work takes the master work as input, so each shot version records
  the master version it comes from
"""
import os
import stat
import unittest

import utils
from pulse.api import Connection
import pulse.config as cfg
from pulse.exception import PulseError

project_name = "work_repr_test"
storage_name = "main_storage"


def write(path, content=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def read(path):
    with open(path) as f:
        return f.read()


class WorkRepresentationTestCase(unittest.TestCase):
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

    def other_machine(self, name):
        prj = self.cnx.get_project(project_name)
        prj.set_local_roots(utils.sandbox_work_path + "_" + name, utils.sandbox_products_path + "_" + name)
        prj.initialize_sandbox()
        return prj

    def publish_textures(self):
        tex_work = self.prj.create_resource("anna-tex").checkout()
        write(os.path.join(tex_work.directory, "tex.psd"))
        write(os.path.join(tex_work.output_directory, "ld", "diffuse.png"), "tex ld v1")
        return tex_work, tex_work.publish()


class TestWorkAsInput(WorkRepresentationTestCase):
    def test_work_is_a_reserved_representation_name(self):
        work = self.prj.create_resource("anna-mdl").checkout()
        write(os.path.join(work.directory, "mdl.blend"))
        write(os.path.join(work.output_directory, cfg.work_representation, "mdl.abc"))
        with self.assertRaises(PulseError):
            work.publish()
        with self.assertRaises(PulseError):
            work.set_product_inputs(cfg.work_representation, [])

    def test_published_work_as_input_with_its_inputs(self):
        self.publish_textures()
        rig_work = self.prj.create_resource("anna-rig").checkout()
        rig_work.add_input("anna-tex/ld", input_name="tex_ld")
        write(os.path.join(rig_work.directory, "anna_rig.blend"), "inputs/tex_ld/diffuse.png")
        rig_v1 = rig_work.publish()
        self.assertIn(cfg.work_representation, rig_v1.representations)

        # on another machine, a lookdev artist takes the rig work as input
        prj_b = self.other_machine("lookdev")
        lookdev_work = prj_b.create_resource("anna-lookdev").checkout()
        lookdev_work.add_input("anna-rig/work")
        self.assertEqual(lookdev_work.get_inputs(), {"anna-rig/work": "anna-rig@1/work"})

        # the work file is there, and the path it contains reaches the texture through the rebuilt inputs
        work_file = os.path.join(lookdev_work.input_directory, "anna-rig~work", "anna_rig.blend")
        self.assertEqual(read(os.path.join(os.path.dirname(work_file), read(work_file))), "tex ld v1")
        # it's in the read only cache, not checked out
        rig_v1_b = prj_b.get_published_version("anna-rig@1")
        self.assertTrue(rig_v1_b.is_local(cfg.work_representation))
        mode = os.stat(os.path.join(rig_v1_b.product_directory, cfg.work_representation, "anna_rig.blend")).st_mode
        self.assertFalse(mode & stat.S_IWUSR)

    def test_local_work_as_input(self):
        rig_work = self.prj.create_resource("anna-rig").checkout()
        write(os.path.join(rig_work.directory, "anna_rig.blend"), "work in progress")
        lookdev_work = self.prj.create_resource("anna-lookdev").checkout()
        lookdev_work.add_input("anna-rig/work", consider_work_product=True)
        linked = os.path.join(lookdev_work.input_directory, "anna-rig~work", "anna_rig.blend")
        self.assertEqual(read(linked), "work in progress")


class TestLastPerRepresentation(WorkRepresentationTestCase):
    def test_last_version_containing_the_representation(self):
        work = self.prj.create_resource("sh010-lighting").checkout()
        write(os.path.join(work.directory, "sh010.blend"), "v1")
        write(os.path.join(work.output_directory, "main", "lights.usda"))
        work.publish()
        # the second version has only a work (ie: written by a master, not produced yet)
        write(os.path.join(work.directory, "sh010.blend"), "v2")
        work.publish()

        self.assertEqual(self.prj.get_published_version("sh010-lighting").version, 2)
        self.assertEqual(self.prj.get_published_version("sh010-lighting/work").version, 2)
        self.assertEqual(self.prj.get_published_version("sh010-lighting/main").version, 1)
        comp_work = self.prj.create_resource("sh010-comp").checkout()
        comp_work.add_input("sh010-lighting")
        self.assertEqual(comp_work.get_inputs(), {"sh010-lighting": "sh010-lighting@1/main"})


class TestMasterAndShots(WorkRepresentationTestCase):
    """
    a master work and its shots : each shot work takes the master work as input, so each shot version
    records the master version it comes from. A pipeline tool can update the shots from its own sandbox.
    """
    def setUp(self):
        WorkRepresentationTestCase.setUp(self)
        master_work = self.prj.create_resource("seq010-master").checkout()
        write(os.path.join(master_work.directory, "master.blend"), "master v1")
        master_work.publish()
        self.master_work = master_work
        self.prj.create_resource("sh010-lighting")

    def tool_project(self):
        prj = self.cnx.get_project(project_name)
        prj.set_local_roots(utils.sandbox_work_path + "_tool", utils.sandbox_products_path + "_tool")
        prj.initialize_sandbox()
        return prj

    def test_shot_version_records_the_master_version(self):
        shot_work = self.tool_project().get_resource("sh010-lighting").checkout()
        shot_work.add_input("seq010-master/work")
        write(os.path.join(shot_work.directory, "shot.blend"), "inputs/seq010-master~work/master.blend")
        write(os.path.join(shot_work.output_directory, "main", "lights.usda"))
        shot_v1 = shot_work.publish()
        self.assertEqual(shot_v1.work_inputs, {"seq010-master/work": "seq010-master@1/work"})
        # the path written in the shot work reaches the master work
        master_file = os.path.join(shot_work.directory, read(os.path.join(shot_work.directory, "shot.blend")))
        self.assertEqual(read(master_file), "master v1")

        # the master evolves, the tool updates the shot : the new shot version records the new master version
        write(os.path.join(self.master_work.directory, "master.blend"), "master v2")
        self.master_work.publish()
        shot_work.update_input("seq010-master/work")
        self.assertEqual(read(master_file), "master v2")
        write(os.path.join(shot_work.output_directory, "main", "lights.usda"))
        shot_v2 = shot_work.publish()
        self.assertEqual(shot_v2.work_inputs, {"seq010-master/work": "seq010-master@2/work"})

    def test_lighter_takes_the_shot_over(self):
        shot_work = self.tool_project().get_resource("sh010-lighting").checkout()
        shot_work.add_input("seq010-master/work")
        write(os.path.join(shot_work.directory, "shot.blend"), "from master")
        shot_work.publish()

        # a lighter checks the shot out on its machine, with the master work it references
        prj_b = self.other_machine("lighter")
        lighter_work = prj_b.get_resource("sh010-lighting").checkout()
        self.assertEqual(read(os.path.join(lighter_work.directory, "shot.blend")), "from master")
        self.assertEqual(read(os.path.join(lighter_work.input_directory, "seq010-master~work", "master.blend")),
                         "master v1")


if __name__ == '__main__':
    unittest.main()
