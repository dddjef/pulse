"""
Tests of the standalone interface (gui/pulse_gui.py), run offscreen.
The modal calls (dialogs, questions, file explorer) go through MainWindow helpers replaced here.
Skipped if PyQt5 is not installed.
"""
import os
import sys
import tempfile
import unittest

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtCore import QSettings
    from PyQt5.QtWidgets import QApplication
except ImportError:
    QApplication = None

import utils
from pulse.api import Connection
import pulse.config as cfg

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gui"))

project_name = "gui_test"
storage_name = "main_storage"


def write(path, content=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


@unittest.skipIf(QApplication is None, "PyQt5 is not installed")
class TestGui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        import pulse_gui
        cls.gui = pulse_gui

    def setUp(self):
        utils.reset_test_data()
        cnx = Connection(adapter="json_db", path=utils.json_db_path)
        cnx.add_repository(name=storage_name, adapter="file_storage",
                           path=utils.file_storage_path + "/" + storage_name)
        self.prj = cnx.create_project(project_name, utils.sandbox_work_path, default_repository=storage_name,
                                      product_user_root=utils.sandbox_products_path)
        # a published texture with two products
        tex = self.prj.create_resource("anna-tex").checkout()
        write(os.path.join(tex.directory, "tex.psd"))
        write(os.path.join(tex.add_product("ld"), "diffuse.png"), "ld")
        write(os.path.join(tex.add_product("hd"), "diffuse.png"), "hd")
        tex.publish(comment="first textures")
        tex.trash()

        settings_file = os.path.join(tempfile.mkdtemp(prefix="pulse_gui_settings_"), "settings.ini")
        self.window = self.gui.MainWindow(settings=QSettings(settings_file, QSettings.IniFormat),
                                          auto_connect=False)
        self.answers = []
        self.opened = []
        self.window.confirm = lambda text: self.answers.pop(0)
        self.window.ask_text = lambda title, label, default="": (self.answers.pop(0), True)
        self.window.ask_item = lambda title, label, items: (self.answers.pop(0), True)
        self.window.run_dialog = lambda dialog: None
        self.window.open_path = self.opened.append
        self.assertTrue(self.window.update_connection("json_db", utils.json_db_path, "", "", ""))
        self.assertEqual(self.window.project.name, project_name)

    def tearDown(self):
        self.window.close()

    # helpers

    def labels(self, parent=None):
        parent = parent or self.window.treeWidget.invisibleRootItem()
        return [parent.child(i).text(0) for i in range(parent.childCount())]

    def item(self, key):
        item = self.window.find_item(key)
        self.assertIsNotNone(item, key)
        return item

    def expand(self, key):
        item = self.item(key)
        item.setExpanded(True)
        return item

    def message(self):
        return self.window.message_label.text()

    def project_mode(self):
        self.window.project_pushButton.setChecked(True)
        self.window.refresh()

    def check_all_items(self):
        """every item gives details and a menu without error"""
        for item in self.window.iterate_items():
            if isinstance(item, self.gui.PulseItem) and item.kind != self.gui.PLACEHOLDER:
                self.assertTrue(self.window.get_details(item), item.key)
                self.assertTrue(self.window.get_menu_actions(item), item.key)

    def checkout_rig(self):
        self.window.create_resource()
        dialog = self.gui.CreateResourceWindow(self.window, "anna")
        dialog.typeCustom_radioButton.setChecked(True)
        dialog.typeCustom_lineEdit.setText("rig")
        dialog.create_resource()
        work_area = self.window.checkout(self.item("resource:anna-rig"))
        self.assertIsNotNone(work_area)
        return work_area

    # tests

    def test_project_tree_lists_resources_versions_and_products(self):
        self.assertEqual(self.labels(), ["anna-tex"])
        resource_item = self.expand("resource:anna-tex")
        self.assertEqual(self.labels(resource_item), ["V001"])
        version_item = self.item("version:anna-tex@1")
        self.assertEqual(self.labels(version_item), ["_work", "hd", "ld"])
        self.assertEqual(version_item.toolTip(0), "first textures")
        self.check_all_items()

    def test_details(self):
        self.expand("resource:anna-tex")
        details = dict(self.window.get_details(self.item("product:anna-tex@1/ld")))
        self.assertEqual(details["uri"], "anna-tex@1/ld")
        self.assertEqual(details["files"], ["/diffuse.png"])
        self.assertEqual(details["produced by"], "V001")
        details = dict(self.window.get_details(self.item("resource:anna-tex")))
        self.assertEqual(details["last version"], "V001")
        self.assertIsNone(details["locked by"])

    def test_filters_and_templates(self):
        self.prj.create_template("rig")
        self.window.refresh()
        self.assertEqual(self.labels(), ["anna-tex"])
        self.window.filterTemplates_checkBox.setChecked(True)
        self.assertEqual(self.labels(), ["_template-rig", "anna-tex"])
        self.window.filterType_lineEdit.setText("rig")
        self.window.refresh()
        self.assertEqual(self.labels(), ["_template-rig"])

    def test_create_resource_and_template_dialogs(self):
        dialog = self.gui.CreateResourceTemplateWindow(self.window)
        dialog.type_lineEdit.setText("rig")
        dialog.create_template()
        template = self.prj.get_resource("_template-rig").checkout()
        write(os.path.join(template.directory, "__entity___rig.blend"))
        template.publish()
        template.trash()
        dialog = self.gui.CreateResourceWindow(self.window, "anna")
        self.assertEqual(dialog.template_types, ["rig"])
        dialog.create_resource()
        self.assertEqual(self.window.treeWidget.currentItem().key, "resource:anna-rig")
        # the version 0 comes from the template
        self.assertEqual(self.prj.get_resource("anna-rig").list_versions(), [0])
        # a resource created from another one
        dialog = self.gui.CreateResourceWindow(self.window, "bob")
        dialog.typeCustom_radioButton.setChecked(True)
        dialog.typeCustom_lineEdit.setText("tex")
        dialog.sourceResource_lineEdit.setText("anna-tex")
        dialog.create_resource()
        self.assertEqual(self.prj.get_resource("bob-tex").resource_template, "anna-tex")
        # errors are shown, not raised
        dialog = self.gui.CreateResourceWindow(self.window, "")
        dialog.create_resource()
        self.assertIn("ERROR", self.message().upper())

    def test_checkout_publish_and_products(self):
        work_area = self.checkout_rig()
        self.assertTrue(self.window.sandbox_mode())
        self.assertEqual(self.window.treeWidget.currentItem().key, "work_area:anna-rig")
        self.assertEqual(self.labels(self.item("work_area:anna-rig")), ["_work"])

        # add a product from the menu
        self.answers = ["ld"]
        self.window.add_product(self.item("work_area:anna-rig"))
        self.assertEqual(self.labels(self.item("work_area:anna-rig")), ["_work", "ld  (empty)"])
        write(os.path.join(work_area.directory, "anna_rig.blend"))
        write(os.path.join(work_area.get_product_path("ld"), "rig.blend"))
        self.window.refresh()
        self.assertEqual(self.labels(self.item("work_area:anna-rig")), ["_work", "ld"])
        self.check_all_items()

        # publish
        dialog = self.gui.PublishWindow(self.window, work_area)
        self.assertEqual(dialog.changes_tableWidget.rowCount(), 2)
        dialog.comment_plainTextEdit.setPlainText("first rig")
        dialog.publish()
        self.assertEqual(dialog.published_version.uri, "anna-rig@1")
        self.assertIn("Published anna-rig@1", self.message())

        # the new version in the project tree
        self.project_mode()
        resource_item = self.expand("resource:anna-rig")
        self.assertEqual(self.labels(resource_item)[0], "V001")
        self.assertEqual(self.labels(self.item("version:anna-rig@1")), ["_work", "ld"])
        self.assertIsNotNone(self.item("resource:anna-rig").icon(0))
        self.check_all_items()

    def test_checkout_an_existing_work_area_selects_it(self):
        self.checkout_rig()
        self.project_mode()
        self.assertIsNone(self.window.checkout(self.item("resource:anna-rig")))
        self.assertIn("already exists", self.message())
        self.assertEqual(self.window.treeWidget.currentItem().key, "work_area:anna-rig")

    def test_checkout_version(self):
        tex = self.prj.get_resource("anna-tex").checkout()
        write(os.path.join(tex.directory, "tex_v2.psd"))
        tex.publish()
        tex.trash()
        self.answers = ["V001"]
        work_area = self.window.checkout_version(self.item("resource:anna-tex"))
        self.assertEqual(work_area.version, 3)
        self.assertTrue(os.path.exists(os.path.join(work_area.directory, "tex.psd")))
        self.assertFalse(os.path.exists(os.path.join(work_area.directory, "tex_v2.psd")))

    def test_locked_resource_checkout(self):
        resource = self.prj.get_resource("anna-tex")
        resource.set_lock(True, user="someone", steal=True)
        self.window.refresh()
        item = self.item("resource:anna-tex")
        self.assertEqual(item.toolTip(0), "locked by someone")
        labels = [entry[0] for entry in self.window.get_menu_actions(item) if entry]
        self.assertIn("Steal Lock From someone", labels)
        self.answers = [False]
        self.assertIsNone(self.window.checkout(item))
        self.answers = [True]
        work_area = self.window.checkout(self.item("resource:anna-tex"))
        self.assertTrue(os.path.exists(os.path.join(work_area.directory, "tex.psd")))

    def test_lock_unlock_and_steal(self):
        item = self.item("resource:anna-tex")
        self.window.set_lock(item, True)
        self.assertEqual(self.prj.get_resource("anna-tex").lock_user, self.window.connection.user_name)
        self.window.set_lock(item, False)
        self.assertFalse(self.prj.get_resource("anna-tex").lock_state)
        self.prj.get_resource("anna-tex").set_lock(True, user="someone", steal=True)
        self.answers = [False]
        self.window.set_lock(item, True)
        self.assertEqual(self.prj.get_resource("anna-tex").lock_user, "someone")
        self.answers = [True]
        self.window.set_lock(item, True)
        self.assertEqual(self.prj.get_resource("anna-tex").lock_user, self.window.connection.user_name)

    def test_omit_and_restore(self):
        self.expand("resource:anna-tex")
        self.answers = [True]
        self.window.set_omitted(self.item("version:anna-tex@1"), True)
        self.assertEqual(self.item("version:anna-tex@1").text(0), "V001  (omitted)")
        self.assertIsNone(self.prj.get_resource("anna-tex").get_last_version())
        self.window.set_omitted(self.item("version:anna-tex@1"), False)
        self.assertEqual(self.item("version:anna-tex@1").text(0), "V001")

    def test_download_explore_and_local_cache(self):
        self.expand("resource:anna-tex")
        version = self.prj.get_published_version("anna-tex@1")
        if version.is_local():
            version.remove_from_local_products()
        self.window.refresh()
        item = self.item("product:anna-tex@1/ld")
        self.assertEqual([e[0] for e in self.window.get_menu_actions(item) if e][0], "Download")
        self.window.download(item)
        item = self.item("product:anna-tex@1/ld")
        self.assertTrue(version.is_local("ld"))
        self.window.explore_item(item)
        self.assertEqual(self.opened, [os.path.join(version.product_directory, "ld")])

        cache = self.gui.LocalCacheWindow(self.window)
        uris = [cache.products_listWidget.item(i).data(0x0100) for i in range(cache.products_listWidget.count())]
        self.assertIn("anna-tex@1", uris)
        cache.purge()
        self.assertFalse(version.is_local())

    def test_inputs(self):
        work_area = self.checkout_rig()
        inputs = self.gui.InputsWindow(self.window, work_area)
        # typed uri, with a custom name
        inputs.uri_lineEdit.setText("anna-tex/ld")
        inputs.customInputName_lineEdit.setText("tex_ld")
        inputs.add_input()
        self.assertEqual(work_area.get_inputs(), {"tex_ld": "anna-tex@1/ld"})
        # the product selected in the project tree
        self.project_mode()
        self.expand("resource:anna-tex")
        self.window.treeWidget.setCurrentItem(self.item("product:anna-tex@1/hd"))
        inputs.add_input()
        self.assertEqual(work_area.get_inputs()["anna-tex/hd"], "anna-tex@1/hd")
        self.assertEqual(inputs.inputs_tableWidget.rowCount(), 2)
        # update and remove
        inputs.inputs_tableWidget.setCurrentCell(0, 0)
        inputs.update_input()
        self.assertIn("up to date", self.message())
        inputs.remove_input()
        self.assertEqual(list(work_area.get_inputs()), ["tex_ld"])

        # product inputs
        work_area.add_product("ld")
        dialog = self.gui.ProductInputsWindow(self.window, work_area, "ld")
        self.assertEqual(dialog.inputs_listWidget.count(), 1)
        dialog.inputs_listWidget.item(0).setCheckState(2)
        dialog.save()
        self.assertEqual(work_area.get_product_inputs(), {"ld": ["tex_ld"]})
        self.assertTrue(os.path.exists(os.path.join(work_area.get_product_path("ld"), cfg.work_input_dir, "tex_ld",
                                                    "diffuse.png")))

    def test_add_as_input_from_project_tree(self):
        work_area = self.checkout_rig()
        self.project_mode()
        self.expand("resource:anna-tex")
        self.answers = ["anna-rig", "tex_hd"]
        self.window.add_as_input(self.item("product:anna-tex@1/hd"))
        self.assertEqual(work_area.get_inputs(), {"tex_hd": "anna-tex@1/hd"})

    def test_restore_revert_and_trash(self):
        work_area = self.checkout_rig()
        write(os.path.join(work_area.directory, "anna_rig.blend"))
        write(os.path.join(work_area.add_product("ld"), "rig.blend"))
        work_area.publish()
        self.window.refresh()
        self.window.restore_products(self.item("work_area:anna-rig"), "last")
        self.assertTrue(os.path.exists(os.path.join(work_area.get_product_path("ld"), "rig.blend")))

        write(os.path.join(work_area.directory, "new.blend"))
        self.answers = [True]
        self.window.revert_work_area(self.item("work_area:anna-rig"))
        self.assertFalse(os.path.exists(os.path.join(work_area.directory, "new.blend")))

        self.answers = ["Delete the files"]
        self.window.trash_work_area(self.item("work_area:anna-rig"))
        self.assertEqual(self.labels(), [])
        self.assertFalse(self.prj.get_resource("anna-rig").lock_state)

    def test_remove_work_product(self):
        work_area = self.checkout_rig()
        work_area.add_product("ld")
        self.window.refresh()
        self.answers = [True]
        self.window.remove_work_product(self.item("work_product:anna-rig/ld"))
        self.assertEqual(work_area.get_products(include_empty=True), [])

    def test_product_file_outside_a_product_is_shown(self):
        work_area = self.checkout_rig()
        write(os.path.join(work_area.output_directory, "lost.abc"))
        self.window.refresh()
        self.assertTrue(self.labels(self.item("work_area:anna-rig"))[1].startswith("error : "))

    def test_offline(self):
        self.checkout_rig()
        self.assertTrue(self.window.update_connection("json_db", utils.json_db_path, "", "", "", offline=True))
        self.assertTrue(self.window.sandbox_mode())
        self.assertEqual([self.labels()[0].split()[0]], ["anna-rig"])
        self.assertFalse(self.window.createResource_action.isEnabled())
        self.window.project_pushButton.setChecked(True)
        self.window.refresh()
        self.assertEqual(self.labels(), [])
        self.assertIn("Offline", self.message())


if __name__ == "__main__":
    unittest.main()
