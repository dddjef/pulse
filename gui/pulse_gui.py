"""
Pulse standalone interface.

Two views :
- Project : the resources of the project database, their published versions and the products of each version.
- Sandbox : the user work areas, their work product (_work) and the products being generated in _output.

Run it with : python pulse_gui.py
"""
import os
import sys
import traceback
import webbrowser
from functools import partial

from PyQt5 import QtWidgets
from PyQt5.QtCore import Qt, QSettings
from PyQt5.QtGui import QIcon, QBrush, QColor, QFont, QKeySequence
from PyQt5.QtWidgets import QApplication, QDialog, QTreeWidgetItem, QMenu, QMainWindow, QInputDialog, \
    QMessageBox, QListWidgetItem, QShortcut
from PyQt5.uic import loadUi

import pulse.api as pulse
import pulse.config as pulse_cfg
import pulse.uri_standards as pulse_uri
from pulse.exception import PulseResourceLocked

GUI_DIRECTORY = os.path.dirname(os.path.abspath(__file__))
SETTINGS_DEFAULT_TEXT = "attribute = value"

# tree item kinds
RESOURCE = "resource"
VERSION = "version"
PRODUCT = "product"
WORK_AREA = "work_area"
WORK_PRODUCT = "work_product"
PLACEHOLDER = "placeholder"

GREY = QBrush(QColor("grey"))


def ui_path(filename):
    return os.path.join(GUI_DIRECTORY, filename)


def icon(name):
    return QIcon(os.path.join(GUI_DIRECTORY, "icons", name + ".png"))


def text_settings_to_dict(text):
    settings = {}
    for prm in (text or "").split("\n"):
        if "=" in prm:
            key, value = prm.split("=", 1)
            settings[key.strip()] = value.strip()
    return settings


def version_label(version):
    return pulse_cfg.DEFAULT_VERSION_PREFIX + str(version).zfill(pulse_cfg.DEFAULT_VERSION_PADDING)


def product_uri(version_uri, product_name):
    return version_uri + "/" + product_name


def change_label(path):
    """
    WorkArea.status keys : a work file path, or "product-" + a product file path
    """
    if path.startswith("product-"):
        return pulse_cfg.work_output_dir + path[len("product-"):]
    return path


def repository_choices(main_window):
    """
    return the repository names, the display names (default marked) and the default index
    """
    names = list(main_window.connection.get_repositories().keys())
    default = main_window.project.default_repository if main_window.project else None
    display = [name + " (default)" if name == default else name for name in names]
    index = names.index(default) if default in names else 0
    return names, display, index


class PulseItem(QTreeWidgetItem):
    """
    a tree item holding a pulse object.
    kind : RESOURCE (Resource), VERSION (PublishedVersion), PRODUCT (PublishedVersion + product name),
    WORK_AREA (WorkArea), WORK_PRODUCT (WorkArea + product name, the _work product is the work area itself)
    """
    def __init__(self, label, kind, node=None, product=None):
        super(PulseItem, self).__init__([label])
        self.kind = kind
        self.node = node
        self.product = product

    @property
    def key(self):
        """
        a stable identifier, used to restore the selection and the expanded items after a refresh
        """
        if self.kind in (RESOURCE, VERSION):
            return self.kind + ":" + self.node.uri
        if self.kind == PRODUCT:
            return self.kind + ":" + self.node.uri + "/" + self.product
        # a work area version changes when it's published : its key is the resource uri
        if self.kind == WORK_AREA:
            return self.kind + ":" + self.node.resource.uri
        if self.kind == WORK_PRODUCT:
            return self.kind + ":" + self.node.resource.uri + "/" + self.product
        return None

    @property
    def uri(self):
        if self.kind in (PRODUCT, WORK_PRODUCT):
            return product_uri(self.node.uri, self.product)
        return self.node.uri


class LocalCacheWindow(QDialog):
    """
    the published versions downloaded in the local cache, with the number of work areas or versions using them
    """
    def __init__(self, main_window):
        super(LocalCacheWindow, self).__init__(main_window)
        loadUi(ui_path("products_local_cache.ui"), self)
        self.mainWindow = main_window
        self.project = main_window.project
        self.products_listWidget.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.process_pushButton.clicked.connect(self.remove)
        self.purge_pushButton.clicked.connect(self.purge)
        self.showUnused_checkBox.stateChanged.connect(self.update_list)
        self.unusedDays_spinBox.valueChanged.connect(self.update_list)
        self.update_list()

    def update_list(self):
        self.products_listWidget.clear()
        for uri in self.project.list_published_versions(local_only=True):
            try:
                version = self.project.get_published_version(uri)
            except Exception as ex:
                self.mainWindow.show_exception(ex)
                continue
            unused_time = version.get_unused_time()
            if self.showUnused_checkBox.isChecked():
                if unused_time < self.unusedDays_spinBox.value() * 86400:
                    continue
            users = version.get_product_users()
            if users:
                text = uri + "  (used by " + str(len(users)) + ")"
            else:
                text = uri + "  (unused for " + str(int(max(unused_time, 0) // 86400)) + " days)"
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, uri)
            item.setToolTip("\n".join(users))
            self.products_listWidget.addItem(item)

    def remove(self):
        removed = 0
        for item in self.products_listWidget.selectedItems():
            uri = item.data(Qt.UserRole)
            try:
                self.project.get_published_version(uri).remove_from_local_products()
                removed += 1
            except Exception as ex:
                self.mainWindow.show_exception(ex)
        self.update_list()
        self.mainWindow.message_user(str(removed) + " version(s) removed from the local cache")
        self.mainWindow.reload()

    def purge(self):
        try:
            purged = self.project.purge_unused_local_products(unused_days=self.unusedDays_spinBox.value())
        except Exception as ex:
            self.mainWindow.show_exception(ex)
            return
        self.update_list()
        self.mainWindow.message_user(str(len(purged)) + " version(s) purged from the local cache")
        self.mainWindow.reload()


class CreateResourceTemplateWindow(QDialog):
    def __init__(self, main_window):
        super(CreateResourceTemplateWindow, self).__init__(main_window)
        loadUi(ui_path("create_resource_template.ui"), self)
        self.mainWindow = main_window
        self.repositories, display, index = repository_choices(main_window)
        self.repository_comboBox.addItems(display)
        self.repository_comboBox.setCurrentIndex(index)
        self.create_pushButton.clicked.connect(self.create_template)

    def create_template(self):
        try:
            template = self.mainWindow.project.create_template(
                self.type_lineEdit.text().strip(),
                repository=self.repositories[self.repository_comboBox.currentIndex()]
            )
        except Exception as ex:
            self.mainWindow.show_exception(ex)
            return
        self.mainWindow.message_user("Template created : " + template.uri)
        # turn the "show templates" filter on, to see the created template
        self.mainWindow.filterTemplates_checkBox.setChecked(True)
        self.mainWindow.reload(select_key=RESOURCE + ":" + template.uri)
        self.accept()


class InputsWindow(QDialog):
    """
    edit the inputs of a work area (the inputs of its _work product)
    """
    def __init__(self, main_window, work_area):
        super(InputsWindow, self).__init__(main_window)
        loadUi(ui_path("edit_inputs.ui"), self)
        self.mainWindow = main_window
        self.work_area = work_area
        self.setWindowTitle(work_area.resource.uri + " inputs")
        self.addInput_pushButton.clicked.connect(self.add_input)
        self.removeInput_pushButton.clicked.connect(self.remove_input)
        self.update_pushButton.clicked.connect(self.update_input)
        self.close_pushButton.clicked.connect(self.close)
        self.inputs_tableWidget.setColumnWidth(0, 180)
        self.update_inputs_list()

    def update_inputs_list(self):
        inputs = self.work_area.get_inputs()
        self.inputs_tableWidget.setRowCount(len(inputs))
        for row, (input_name, uri) in enumerate(sorted(inputs.items())):
            self.inputs_tableWidget.setItem(row, 0, QtWidgets.QTableWidgetItem(input_name))
            self.inputs_tableWidget.setItem(row, 1, QtWidgets.QTableWidgetItem(uri))

    def get_uri_to_add(self):
        """
        return the uri to add and if it's a local work area : the typed uri, or the product selected in the tree
        """
        typed = self.uri_lineEdit.text().strip()
        if typed:
            return typed, False
        item = self.mainWindow.treeWidget.currentItem()
        if isinstance(item, PulseItem) and item.kind == PRODUCT:
            return item.uri, False
        if isinstance(item, PulseItem) and item.kind == WORK_PRODUCT:
            if item.node.resource.uri == self.work_area.resource.uri:
                raise pulse.PulseError("a work area can't be its own input")
            # a local work area product : the input follows the work area, not a published version
            return pulse_uri.get_resource_uri(item.node.uri) + "/" + item.product, True
        raise pulse.PulseError("type an uri, or select a product in the tree")

    def add_input(self):
        try:
            uri, consider_work_area = self.get_uri_to_add()
            input_name = self.customInputName_lineEdit.text().strip() or None
            self.work_area.add_input(uri, input_name=input_name, consider_work_area=consider_work_area)
        except Exception as ex:
            self.mainWindow.show_exception(ex)
            return
        self.mainWindow.message_user("Input added : " + uri)
        self.uri_lineEdit.clear()
        self.customInputName_lineEdit.clear()
        self.update_inputs_list()
        self.mainWindow.reload()

    def get_selected_input(self):
        row = self.inputs_tableWidget.currentRow()
        if row < 0 or not self.inputs_tableWidget.item(row, 0):
            self.mainWindow.message_user("Select an input", "ERROR")
            return None, None
        return self.inputs_tableWidget.item(row, 0).text(), self.inputs_tableWidget.item(row, 1).text()

    def remove_input(self):
        input_name, uri = self.get_selected_input()
        if not input_name:
            return
        try:
            self.work_area.remove_input(input_name)
        except Exception as ex:
            self.mainWindow.show_exception(ex)
            return
        self.mainWindow.message_user("Input removed : " + input_name)
        self.update_inputs_list()
        self.mainWindow.reload()

    def update_input(self):
        input_name, uri = self.get_selected_input()
        if not input_name:
            return
        try:
            new_version = self.work_area.update_input(input_name)
        except Exception as ex:
            self.mainWindow.show_exception(ex)
            return
        new_uri = self.work_area.get_inputs()[input_name]
        if new_uri != uri:
            self.mainWindow.message_user("Input updated to : " + new_uri)
        else:
            self.mainWindow.message_user("Input already up to date : " + uri)
        self.update_inputs_list()
        self.mainWindow.reload()
        return new_version


class ProductInputsWindow(QDialog):
    """
    choose which work area inputs a product uses : they're linked in its _inputs directory
    """
    def __init__(self, main_window, work_area, product):
        super(ProductInputsWindow, self).__init__(main_window)
        loadUi(ui_path("product_inputs.ui"), self)
        self.mainWindow = main_window
        self.work_area = work_area
        self.product = product
        self.setWindowTitle(product + " inputs")
        used = self.work_area.get_product_inputs().get(product, [])
        for input_name, uri in sorted(self.work_area.get_inputs().items()):
            item = QListWidgetItem(input_name + "  (" + uri + ")")
            item.setData(Qt.UserRole, input_name)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if input_name in used else Qt.Unchecked)
            self.inputs_listWidget.addItem(item)
        if not self.inputs_listWidget.count():
            self.help_label.setText("The work area has no input yet : add inputs to the work area first.")
        self.save_pushButton.clicked.connect(self.save)
        self.cancel_pushButton.clicked.connect(self.reject)

    def checked_inputs(self):
        names = []
        for index in range(self.inputs_listWidget.count()):
            item = self.inputs_listWidget.item(index)
            if item.checkState() == Qt.Checked:
                names.append(item.data(Qt.UserRole))
        return names

    def save(self):
        try:
            self.work_area.set_product_inputs(self.product, self.checked_inputs())
        except Exception as ex:
            self.mainWindow.show_exception(ex)
            return
        self.mainWindow.message_user("Inputs of " + self.product + " saved")
        self.mainWindow.reload()
        self.accept()


class PublishWindow(QDialog):
    """
    show the work area changes and publish it
    """
    def __init__(self, main_window, work_area):
        super(PublishWindow, self).__init__(main_window)
        loadUi(ui_path("publish.ui"), self)
        self.mainWindow = main_window
        self.work_area = work_area
        self.published_version = None
        self.setWindowTitle("Publish " + work_area.resource.uri + " " + version_label(work_area.version))
        changes = work_area.status()
        self.changes_tableWidget.setRowCount(len(changes))
        for row, (path, change) in enumerate(sorted(changes.items())):
            self.changes_tableWidget.setItem(row, 0, QtWidgets.QTableWidgetItem(change_label(path)))
            self.changes_tableWidget.setItem(row, 1, QtWidgets.QTableWidgetItem(change))
        self.changes_tableWidget.setColumnWidth(0, 380)
        if not changes:
            self.changes_label.setText("No change since the last version")
        products = work_area.get_products()
        expected = work_area.resource.expected_products
        missing = [p for p in expected if p not in products]
        text = "Products : " + (", ".join(products) if products else "none")
        if missing:
            text += "   —   missing expected : " + ", ".join(missing)
        self.products_label.setText(text)
        self.publish_pushButton.clicked.connect(self.publish)
        self.cancel_pushButton.clicked.connect(self.reject)

    def publish(self):
        try:
            self.published_version = self.work_area.publish(
                comment=self.comment_plainTextEdit.toPlainText(),
                keep_products=self.keepProducts_checkBox.isChecked(),
                allow_incomplete=self.allowIncomplete_checkBox.isChecked(),
                restore_template_products=self.restoreTemplateProducts_checkBox.isChecked(),
            )
        except Exception as ex:
            self.mainWindow.show_exception(ex)
            return
        message = "Published " + self.published_version.uri
        unchanged = getattr(self.published_version, "unchanged_products", None)
        if unchanged:
            message += " (unchanged products : " + ", ".join(unchanged) + ")"
        self.mainWindow.message_user(message)
        self.mainWindow.reload()
        self.accept()


class CreateResourceWindow(QDialog):
    def __init__(self, main_window, entity_name=""):
        super(CreateResourceWindow, self).__init__(main_window)
        loadUi(ui_path("create_resource.ui"), self)
        self.mainWindow = main_window
        self.created_resource = None
        self.typeFromTemplate_radioButton.clicked.connect(self.type_from_template_checked)
        self.typeCustom_radioButton.clicked.connect(self.type_custom_checked)
        self.entityName_lineEdit.setText(entity_name)
        self.createResource_pushButton.clicked.connect(self.create_resource)
        self.template_types = [
            pulse_uri.convert_to_dict(uri)["resource_type"]
            for uri in main_window.project.list_resources(pulse_cfg.template_name + "-*")
        ]
        self.typeTemplate_comboBox.addItems(self.template_types)
        if not self.template_types:
            self.typeCustom_radioButton.setChecked(True)
            self.type_custom_checked()
        self.repositories, display, index = repository_choices(main_window)
        self.repository_comboBox.clear()
        self.repository_comboBox.addItems(display)
        self.repository_comboBox.setCurrentIndex(index)

    def get_uri(self):
        entity_name = self.entityName_lineEdit.text().strip()
        if self.typeFromTemplate_radioButton.isChecked():
            resource_type = self.typeTemplate_comboBox.currentText()
        else:
            resource_type = self.typeCustom_lineEdit.text().strip()
        if not entity_name or not resource_type:
            raise pulse.PulseError("an entity name and a resource type are needed")
        return pulse_uri.convert_from_dict({"entity": entity_name, "resource_type": resource_type})

    def create_resource(self):
        try:
            uri = self.get_uri()
            source_resource = None
            source_uri = self.sourceResource_lineEdit.text().strip()
            if source_uri:
                source_resource = self.mainWindow.project.get_resource(source_uri)
                if not source_resource:
                    raise pulse.PulseError("unknown source resource : " + source_uri)
            self.created_resource = self.mainWindow.project.create_resource(
                uri,
                repository=self.repositories[self.repository_comboBox.currentIndex()],
                source_resource=source_resource,
                publish_template=self.publishTemplate_checkBox.isChecked()
            )
        except Exception as ex:
            self.mainWindow.show_exception(ex)
            return
        self.mainWindow.message_user("Resource created : " + self.created_resource.uri)
        self.mainWindow.project_pushButton.setChecked(True)
        self.mainWindow.reload(select_key=RESOURCE + ":" + self.created_resource.uri)
        self.accept()

    def type_from_template_checked(self):
        self.typeTemplate_comboBox.setEnabled(True)
        self.typeCustom_lineEdit.setEnabled(False)

    def type_custom_checked(self):
        self.typeTemplate_comboBox.setEnabled(False)
        self.typeCustom_lineEdit.setEnabled(True)


class ProjectWindow(QDialog):
    def __init__(self, main_window, repositories):
        super(ProjectWindow, self).__init__(main_window)
        loadUi(ui_path("create_project.ui"), self)
        self.createProject_pushButton.clicked.connect(self.create_project)
        self.mainWindow = main_window
        self.repository_comboBox.clear()
        self.repository_comboBox.addItems(list(repositories))
        self.sandboxPath_lineEdit.setText(os.path.join(os.path.expanduser("~"), "pulse_sandbox"))
        self.productsPath_lineEdit.setText(os.path.join(os.path.expanduser("~"), "pulse_products"))
        self.sandboxPath_lineEdit.setToolTip("environment variables are allowed, ie : $HOME/pulse_sandbox")
        self.productsPath_lineEdit.setToolTip("environment variables are allowed, ie : $HOME/pulse_products")

    def create_project(self):
        name = self.name_lineEdit.text().strip()
        try:
            self.mainWindow.connection.create_project(
                project_name=name,
                work_user_root=self.sandboxPath_lineEdit.text(),
                default_repository=self.repository_comboBox.currentText(),
                product_user_root=self.productsPath_lineEdit.text(),
            )
        except Exception as ex:
            self.mainWindow.show_exception(ex)
            return
        self.mainWindow.message_user("Project created : " + name)
        self.mainWindow.settings.setValue('current_project', name)
        self.mainWindow.update_project_list()
        self.accept()


class RepositoryWindow(QDialog):
    def __init__(self, main_window):
        super(RepositoryWindow, self).__init__(main_window)
        loadUi(ui_path("create_repository.ui"), self)
        self.saveButton.clicked.connect(self.add_repository)
        self.typeComboBox.addItems(pulse.get_adapter_list("repository"))
        self.mainWindow = main_window
        self.settings_textEdit.setPlaceholderText(SETTINGS_DEFAULT_TEXT)

    def add_repository(self):
        try:
            self.mainWindow.connection.add_repository(
                name=self.name_lineEdit.text().strip(),
                adapter=self.typeComboBox.currentText(),
                login=self.username_lineEdit.text(),
                password=self.password_lineEdit.text(),
                **text_settings_to_dict(self.settings_textEdit.toPlainText())
            )
        except Exception as ex:
            self.mainWindow.show_exception(ex)
            return
        self.mainWindow.message_user("Repository added : " + self.name_lineEdit.text())
        self.accept()


class ConnectWindow(QDialog):
    def __init__(self, main_window):
        super(ConnectWindow, self).__init__(main_window)
        loadUi(ui_path("connect_database.ui"), self)
        self.connectButton.clicked.connect(self.connect_button)
        self.adapters = pulse.get_adapter_list("database")
        self.typeComboBox.addItems(self.adapters)
        self.mainWindow = main_window
        self.settings_textEdit.setPlaceholderText(SETTINGS_DEFAULT_TEXT)
        settings = self.mainWindow.settings
        if not settings.contains('db_type'):
            return
        if settings.value('db_type') in self.adapters:
            self.typeComboBox.setCurrentIndex(self.adapters.index(settings.value('db_type')))
        self.path_lineEdit.setText(settings.value('path') or "")
        self.username_lineEdit.setText(settings.value('username') or "")
        self.password_lineEdit.setText(settings.value('password') or "")
        self.settings_textEdit.setPlainText(settings.value('connection_settings') or "")
        self.offline_checkBox.setChecked(settings.value('offline') in (True, "true"))

    def connect_button(self):
        connected = self.mainWindow.update_connection(
            self.typeComboBox.currentText(),
            self.path_lineEdit.text(),
            self.username_lineEdit.text(),
            self.password_lineEdit.text(),
            self.settings_textEdit.toPlainText(),
            offline=self.offline_checkBox.isChecked()
        )
        if not connected:
            return
        if self.saveConnectionSettingscheckBox.isChecked():
            settings = self.mainWindow.settings
            settings.setValue('db_type', self.typeComboBox.currentText())
            settings.setValue('path', self.path_lineEdit.text())
            settings.setValue('username', self.username_lineEdit.text())
            settings.setValue('password', self.password_lineEdit.text())
            settings.setValue('connection_settings', self.settings_textEdit.toPlainText())
            settings.setValue('offline', self.offline_checkBox.isChecked())
        self.accept()


class MainWindow(QMainWindow):
    def __init__(self, settings=None, auto_connect=True):
        super(MainWindow, self).__init__()
        loadUi(ui_path("main_window.ui"), self)

        self.treeWidget.itemSelectionChanged.connect(self.show_current_item_details)
        self.treeWidget.itemExpanded.connect(self.populate_item)
        self.treeWidget.itemDoubleClicked.connect(self.explore_item)
        self.treeWidget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.treeWidget.customContextMenuRequested.connect(self.tree_rc_menu)
        self.treeWidget.setColumnCount(1)

        self.actionConnect_to_Pulse_Server.triggered.connect(self.open_connect_dialog)
        self.createProject_action.triggered.connect(self.open_create_project_dialog)
        self.createRepository_action.triggered.connect(self.open_repository_page)
        self.createResource_action.triggered.connect(self.create_resource)
        self.createResourceTemplate_action.triggered.connect(self.create_template)
        self.localProducts_action.triggered.connect(self.open_local_cache)

        self.filterEntity_lineEdit.returnPressed.connect(self.refresh)
        self.filterType_lineEdit.returnPressed.connect(self.refresh)
        self.filterTemplates_checkBox.stateChanged.connect(self.refresh)
        self.project_comboBox.activated.connect(self.update_project)
        self.filter_groupBox.setChecked(False)
        self.mode_buttonGroup.buttonClicked.connect(self.refresh)
        QShortcut(QKeySequence("F5"), self, self.refresh)

        self.connection = None
        self.project_list = []
        self.project = None
        self.settings = settings or QSettings('pulse_standalone', 'Main')
        self.set_project_actions_enabled(False)
        self.set_connection_actions_enabled(False)

        if self.settings.contains("window size"):
            try:
                self.resize(self.settings.value('window size'))
                self.move(self.settings.value('window position'))
                if self.settings.value('filter_visible') in (True, "true"):
                    self.filter_groupBox.setChecked(True)
            except Exception as ex:
                self.show_exception(ex)

        if auto_connect and self.settings.contains('db_type'):
            self.show()
            self.message_user("Connecting ...")
            QApplication.processEvents()
            self.update_connection(
                self.settings.value('db_type'),
                self.settings.value('path'),
                self.settings.value('username'),
                self.settings.value('password'),
                self.settings.value('connection_settings'),
                offline=self.settings.value('offline') in (True, "true")
            )
        elif auto_connect:
            self.message_user("No connection settings found : use Connection > Connect to Pulse Server")

    # ---------------------------------------------------------------- user interaction helpers
    # (one place for the modal calls, so they can be replaced in tests)

    def run_dialog(self, dialog):
        return dialog.exec_()

    def ask_text(self, title, label, default=""):
        return QInputDialog.getText(self, title, label, text=default)

    def ask_item(self, title, label, items):
        return QInputDialog.getItem(self, title, label, items, 0, False)

    def confirm(self, text):
        answer = QMessageBox.question(self, "Confirm", text, QMessageBox.Yes | QMessageBox.Cancel,
                                      QMessageBox.Cancel)
        return answer == QMessageBox.Yes

    def open_path(self, path):
        webbrowser.open(path)

    def message_user(self, message_text, message_type="INFO"):
        self.message_label.setText(message_type + ": " + message_text)
        if message_type == "INFO":
            self.message_label.setStyleSheet("")
        else:
            self.message_label.setStyleSheet("background-color: pink;")

    def show_exception(self, exception):
        self.message_user(str(exception), message_type=type(exception).__name__)
        traceback.print_exc()

    # ---------------------------------------------------------------- connection and project

    def set_connection_actions_enabled(self, state):
        self.createRepository_action.setEnabled(state)
        self.createProject_action.setEnabled(state)

    def set_project_actions_enabled(self, state):
        self.createResourceTemplate_action.setEnabled(state)
        self.createResource_action.setEnabled(state)
        self.localProducts_action.setEnabled(state)

    @property
    def offline(self):
        return bool(self.connection and self.connection.offline)

    def update_connection(self, db_type, path, username, password, text_settings, offline=False):
        self.message_user("Connecting to database...")
        try:
            self.connection = pulse.Connection(db_type, path or "", username or "", password or "",
                                               offline=offline, **text_settings_to_dict(text_settings))
            self.project_list = self.connection.get_projects()
        except Exception as ex:
            self.connection = None
            self.show_exception(ex)
            self.setWindowTitle("Pulse -- Disconnected")
            self.set_connection_actions_enabled(False)
            self.set_project_actions_enabled(False)
            return False
        title = "Pulse -- " + (path or db_type)
        if offline:
            title += " (offline)"
            self.sandbox_pushButton.setChecked(True)
        self.setWindowTitle(title)
        self.set_connection_actions_enabled(not offline)
        self.update_project_list()
        self.message_user("Connected" + (" offline" if offline else ""))
        return True

    def update_project_list(self):
        self.project_list = self.connection.get_projects()
        self.project_comboBox.clear()
        self.project_comboBox.addItems(self.project_list)
        last_project = self.settings.value('current_project')
        if last_project in self.project_list:
            self.project_comboBox.setCurrentIndex(self.project_list.index(last_project))
        self.update_project()

    def update_project(self):
        self.clear_displayed_data()
        project_name = self.project_comboBox.currentText()
        if not project_name:
            self.project = None
            self.set_project_actions_enabled(False)
            return
        self.settings.setValue('current_project', project_name)
        try:
            self.project = self.connection.get_project(project_name)
        except Exception as ex:
            self.project = None
            self.show_exception(ex)
            self.set_project_actions_enabled(False)
            return
        self.set_project_actions_enabled(not self.offline)
        self.localProducts_action.setEnabled(True)
        self.refresh()

    # ---------------------------------------------------------------- tree view

    def clear_displayed_data(self):
        self.treeWidget.clear()
        self.tableWidget.setRowCount(0)

    def get_filter_string(self):
        filter_entity = self.filterEntity_lineEdit.text().strip() or "*"
        filter_type = self.filterType_lineEdit.text().strip() or "*"
        return filter_entity + "-" + filter_type

    def is_filtered_template(self, uri):
        if self.filterTemplates_checkBox.isChecked():
            return False
        return pulse_uri.convert_to_dict(uri)["entity"] == pulse_cfg.template_name

    def sandbox_mode(self):
        return self.sandbox_pushButton.isChecked()

    def iterate_items(self, parent=None):
        parent = parent or self.treeWidget.invisibleRootItem()
        for index in range(parent.childCount()):
            child = parent.child(index)
            yield child
            yield from self.iterate_items(child)

    def find_item(self, key):
        for item in self.iterate_items():
            if isinstance(item, PulseItem) and item.key == key:
                return item
        return None

    def refresh(self, *args):
        """
        rebuild the tree and report the number of listed items (user refresh : F5, filters, mode buttons)
        """
        count = self.reload()
        if count is None:
            return
        if self.sandbox_mode():
            self.message_user(str(count) + " work area(s) listed")
        elif not self.offline:
            self.message_user(str(count) + " resource(s) listed")

    def reload(self, select_key=None):
        """
        rebuild the tree, keeping the expanded items and the selection. Return the number of top items, None on error
        """
        if not self.project:
            return None
        expanded = [item.key for item in self.iterate_items() if item.isExpanded()]
        current = self.treeWidget.currentItem()
        if select_key is None and isinstance(current, PulseItem):
            select_key = current.key

        self.clear_displayed_data()
        bold = 'QPushButton {font-weight: bold;}'
        normal = 'QPushButton {font-weight: normal;}'
        self.sandbox_pushButton.setStyleSheet(bold if self.sandbox_mode() else normal)
        self.project_pushButton.setStyleSheet(normal if self.sandbox_mode() else bold)
        try:
            count = self.fill_sandbox_tree() if self.sandbox_mode() else self.fill_project_tree()
        except Exception as ex:
            self.show_exception(ex)
            return None

        # expand the same items, parents first : expanding a resource lists its versions
        for key in expanded:
            item = self.find_item(key)
            if item:
                item.setExpanded(True)
        if select_key:
            # the selected item can be a version of a resource not expanded yet
            if not self.find_item(select_key) and ":" in select_key:
                resource_uri = pulse_uri.get_resource_uri(select_key.split(":", 1)[1])
                resource_item = self.find_item(RESOURCE + ":" + resource_uri)
                if resource_item:
                    resource_item.setExpanded(True)
            item = self.find_item(select_key)
            if item:
                self.treeWidget.setCurrentItem(item)
                self.treeWidget.scrollToItem(item)
        return count

    def fill_project_tree(self):
        if self.offline:
            self.message_user("Offline : only the sandbox is available")
            return 0
        count = 0
        for uri in self.project.list_resources(self.get_filter_string()):
            if self.is_filtered_template(uri):
                continue
            resource = self.project.get_resource(uri)
            if not resource:
                continue
            item = PulseItem(uri, RESOURCE, resource)
            self.style_resource_item(item)
            # the versions are listed when the resource is expanded
            item.addChild(PulseItem("...", PLACEHOLDER))
            self.treeWidget.addTopLevelItem(item)
            count += 1
        return count

    def style_resource_item(self, item):
        resource = item.node
        if resource.lock_state:
            item.setIcon(0, icon("lock"))
            item.setToolTip(0, "locked by " + str(resource.lock_user))
        else:
            item.setIcon(0, QIcon())
            item.setToolTip(0, "")

    def populate_item(self, item):
        """
        list the versions of a resource on its first expansion
        """
        if not isinstance(item, PulseItem) or item.kind != RESOURCE:
            return
        if item.childCount() != 1 or item.child(0).kind != PLACEHOLDER:
            return
        item.takeChildren()
        resource = item.node
        try:
            for version in reversed(resource.list_versions()):
                item.addChild(self.make_version_item(resource.get_commit(version)))
        except Exception as ex:
            self.show_exception(ex)

    def make_version_item(self, published_version):
        label = version_label(published_version.version)
        if published_version.from_template:
            label += "  (template)"
        if published_version.omitted:
            label += "  (omitted)"
        item = PulseItem(label, VERSION, published_version)
        if published_version.comment:
            item.setToolTip(0, published_version.comment)
        if published_version.omitted:
            item.setForeground(0, GREY)
            font = QFont()
            font.setItalic(True)
            item.setFont(0, font)
        origins = published_version.products_origin or {}
        for product in published_version.products:
            product_label = product
            origin = origins.get(product)
            if origin is not None and origin != published_version.version:
                product_label += "  (from " + version_label(origin) + ")"
            product_item = PulseItem(product_label, PRODUCT, published_version, product)
            if published_version.is_local(product):
                product_item.setIcon(0, icon("folder"))
            item.addChild(product_item)
        return item

    def fill_sandbox_tree(self):
        count = 0
        for uri in self.project.list_work_areas(self.get_filter_string()):
            if self.is_filtered_template(uri):
                continue
            work_area = pulse.WorkArea(self.project, uri).read()
            item = PulseItem(uri + "  (work " + version_label(work_area.version) + ")", WORK_AREA, work_area)
            self.treeWidget.addTopLevelItem(item)
            item.addChild(PulseItem(pulse_cfg.work_product, WORK_PRODUCT, work_area, pulse_cfg.work_product))
            try:
                products = work_area.get_products(include_empty=True)
                filled = work_area.get_products()
            except Exception as ex:
                error_item = PulseItem("error : " + str(ex), PLACEHOLDER)
                error_item.setForeground(0, QBrush(QColor("red")))
                item.addChild(error_item)
                count += 1
                continue
            for product in products:
                label = product if product in filled else product + "  (empty)"
                product_item = PulseItem(label, WORK_PRODUCT, work_area, product)
                if product not in filled:
                    product_item.setForeground(0, GREY)
                item.addChild(product_item)
            item.setExpanded(True)
            count += 1
        return count

    # ---------------------------------------------------------------- details

    def show_details(self, rows):
        """
        :param rows: a list of (property, value). A list value is shown on several rows.
        """
        lines = []
        for name, value in rows:
            if isinstance(value, (list, tuple)):
                if not value:
                    lines.append((name, "-"))
                for index, element in enumerate(value):
                    lines.append((name if index == 0 else "", str(element)))
            else:
                lines.append((name, "-" if value in (None, "") else str(value)))
        self.tableWidget.setRowCount(len(lines))
        for row, (name, value) in enumerate(lines):
            self.tableWidget.setItem(row, 0, QtWidgets.QTableWidgetItem(name))
            self.tableWidget.setItem(row, 1, QtWidgets.QTableWidgetItem(value))
        self.tableWidget.horizontalHeader().setStretchLastSection(True)
        self.tableWidget.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        self.tableWidget.resizeColumnToContents(0)

    def get_details(self, item):
        if item.kind == RESOURCE:
            return self.resource_details(item.node)
        if item.kind == VERSION:
            return self.version_details(item.node)
        if item.kind == PRODUCT:
            return self.product_details(item.node, item.product)
        if item.kind == WORK_AREA:
            return self.work_area_details(item.node)
        if item.kind == WORK_PRODUCT:
            return self.work_product_details(item.node, item.product)
        return []

    def resource_details(self, resource):
        resource.db_read()
        work_area = resource.get_work_area()
        template = resource.get_template()
        last_version = resource.get_last_version()
        return [
            ("uri", resource.uri),
            ("repository", resource.repository),
            ("template", template.uri if template else None),
            ("last version", version_label(last_version) if last_version is not None else None),
            ("versions", len(resource.list_versions())),
            ("expected products", resource.expected_products),
            ("locked by", resource.lock_user if resource.lock_state else None),
            ("work area", work_area.directory if work_area else None),
        ]

    def version_details(self, version):
        dependencies = [d["product"] + " <- " + d["input_name"] + " : " + d["uri"] for d in version.get_dependencies()]
        consumers = [c["uri"] + " (" + c["product"] + ")" for c in version.get_consumers()]
        return [
            ("uri", version.uri),
            ("comment", version.comment),
            ("omitted", version.omitted),
            ("from template", version.from_template),
            ("products", version.products),
            ("work files", len(version.files)),
            ("local", version.product_directory if version.is_local() else None),
            ("dependencies", dependencies),
            ("used by", consumers),
        ]

    def product_details(self, version, product):
        if product == pulse_cfg.work_product:
            files = sorted(version.files)
        else:
            prefix = "/" + product + "/"
            files = sorted(path[len(prefix) - 1:] for path in (version.product_files or {}) if path.startswith(prefix))
        inputs = [name + " : " + uri for name, uri in sorted(version.get_inputs(product).items())]
        origin = (version.products_origin or {}).get(product)
        consumers = [c["uri"] + " (as " + c["input_name"] + ")" for c in version.get_consumers(product=product)]
        local_path = os.path.join(version.product_directory, product)
        return [
            ("uri", product_uri(version.uri, product)),
            ("local", local_path if version.is_local(product) else None),
            ("produced by", version_label(origin) if origin is not None else None),
            ("inputs", inputs),
            ("files", files),
            ("used by", consumers),
        ]

    def work_area_details(self, work_area):
        resource = work_area.resource
        try:
            resource.db_read()
            lock = resource.lock_user if resource.lock_state else None
        except Exception:
            lock = "unknown (offline)"
        changes = [change_label(path) + " : " + change for path, change in sorted(work_area.status().items())]
        inputs = [name + " : " + uri for name, uri in sorted(work_area.get_inputs().items())]
        return [
            ("uri", resource.uri),
            ("version", version_label(work_area.version)),
            ("directory", work_area.directory),
            ("locked by", lock),
            ("inputs", inputs),
            ("changes", changes),
        ]

    def work_product_details(self, work_area, product):
        if product == pulse_cfg.work_product:
            inputs = [name + " : " + uri for name, uri in sorted(work_area.get_inputs().items())]
            return [
                ("product", product),
                ("directory", work_area.directory),
                ("inputs", inputs),
            ]
        directory = work_area.get_product_path(product)
        files = []
        for root, dirs, filenames in os.walk(directory):
            dirs[:] = [d for d in dirs if d != pulse_cfg.work_input_dir]
            files += sorted(os.path.relpath(os.path.join(root, f), directory).replace("\\", "/") for f in filenames)
        return [
            ("product", product),
            ("directory", directory),
            ("inputs", work_area.get_product_inputs().get(product, [])),
            ("files", files),
        ]

    def show_current_item_details(self):
        item = self.treeWidget.currentItem()
        if not isinstance(item, PulseItem) or item.kind == PLACEHOLDER:
            self.tableWidget.setRowCount(0)
            return
        try:
            self.show_details(self.get_details(item))
        except Exception as ex:
            self.show_exception(ex)

    # ---------------------------------------------------------------- menus

    def open_connect_dialog(self):
        self.run_dialog(ConnectWindow(self))

    def open_create_project_dialog(self):
        repositories = self.connection.get_repositories().keys()
        if not repositories:
            self.message_user("Create a repository before creating a project", "ERROR")
            return
        self.run_dialog(ProjectWindow(self, repositories))

    def open_repository_page(self):
        self.run_dialog(RepositoryWindow(self))

    def open_local_cache(self):
        self.run_dialog(LocalCacheWindow(self))

    def create_resource(self, item=None):
        entity_name = item.node.entity if isinstance(item, PulseItem) and item.kind == RESOURCE else ""
        self.run_dialog(CreateResourceWindow(self, entity_name))

    def create_template(self, item=None):
        self.run_dialog(CreateResourceTemplateWindow(self))

    def get_menu_actions(self, item):
        """
        return the context menu entries for an item : a list of (label, callback), None for a separator
        """
        if not isinstance(item, PulseItem) or item.kind == PLACEHOLDER:
            if self.sandbox_mode() or self.offline:
                return []
            return [("Create Resource...", partial(self.create_resource, None))]

        if item.kind == RESOURCE:
            resource = item.node
            actions = [
                ("Check Out", partial(self.checkout, item)),
                ("Check Out Version...", partial(self.checkout_version, item)),
                None,
            ]
            if not resource.lock_state:
                actions.append(("Lock", partial(self.set_lock, item, True)))
            elif resource.lock_user == self.connection.user_name:
                actions.append(("Unlock", partial(self.set_lock, item, False)))
            else:
                actions.append(("Steal Lock From " + str(resource.lock_user), partial(self.set_lock, item, True)))
            actions += [None, ("Create Resource...", partial(self.create_resource, item)),
                        ("Copy URI", partial(self.copy_uri, item))]
            return actions

        if item.kind == VERSION:
            version = item.node
            actions = [
                ("Check Out This Version", partial(self.checkout, item)),
                ("Download All Products", partial(self.download, item)),
            ]
            if version.is_local():
                actions.append(("Remove From Local Cache", partial(self.remove_from_cache, item)))
            actions.append(None)
            if version.omitted:
                actions.append(("Restore (cancel omit)", partial(self.set_omitted, item, False)))
            else:
                actions.append(("Omit", partial(self.set_omitted, item, True)))
            actions.append(("Copy URI", partial(self.copy_uri, item)))
            return actions

        if item.kind == PRODUCT:
            actions = []
            if item.node.is_local(item.product):
                actions.append(("Explore", partial(self.explore_item, item)))
            else:
                actions.append(("Download", partial(self.download, item)))
            actions += [
                ("Add As Input To A Work Area...", partial(self.add_as_input, item)),
                ("Copy URI", partial(self.copy_uri, item)),
            ]
            return actions

        if item.kind == WORK_AREA:
            return [
                ("Publish...", partial(self.publish, item)),
                ("Edit Inputs...", partial(self.edit_inputs, item)),
                ("Add Product...", partial(self.add_product, item)),
                None,
                ("Restore Products From Last Version", partial(self.restore_products, item, "last")),
                ("Restore Template Products", partial(self.restore_products, item, "template")),
                ("Update To Last Version", partial(self.update_work_area, item)),
                ("Revert Changes", partial(self.revert_work_area, item)),
                None,
                ("Explore", partial(self.explore_item, item)),
                ("Trash...", partial(self.trash_work_area, item)),
            ]

        if item.kind == WORK_PRODUCT:
            if item.product == pulse_cfg.work_product:
                return [
                    ("Edit Inputs...", partial(self.edit_inputs, item)),
                    ("Explore", partial(self.explore_item, item)),
                ]
            return [
                ("Edit Product Inputs...", partial(self.edit_product_inputs, item)),
                ("Explore", partial(self.explore_item, item)),
                None,
                ("Remove Product", partial(self.remove_work_product, item)),
            ]
        return []

    def tree_rc_menu(self, pos):
        if not self.project:
            return
        item = self.treeWidget.itemAt(pos)
        if item:
            self.treeWidget.setCurrentItem(item)
        actions = self.get_menu_actions(item)
        if not actions:
            return
        rc_menu = QMenu(self.treeWidget)
        for entry in actions:
            if entry is None:
                rc_menu.addSeparator()
            else:
                rc_menu.addAction(entry[0]).triggered.connect(entry[1])
        rc_menu.exec_(self.treeWidget.mapToGlobal(pos))

    # ---------------------------------------------------------------- actions

    def copy_uri(self, item):
        QApplication.clipboard().setText(item.uri)
        self.message_user("Copied : " + item.uri)

    def get_item_path(self, item):
        if item.kind == WORK_AREA:
            return item.node.directory
        if item.kind == WORK_PRODUCT:
            if item.product == pulse_cfg.work_product:
                return item.node.directory
            return item.node.get_product_path(item.product)
        if item.kind == PRODUCT:
            if item.product == pulse_cfg.work_product:
                return os.path.join(item.node.product_directory, pulse_cfg.work_product)
            return os.path.join(item.node.product_directory, item.product)
        if item.kind == VERSION:
            return item.node.product_directory
        return None

    def explore_item(self, item, column=0):
        if not isinstance(item, PulseItem) or item.kind in (RESOURCE, PLACEHOLDER):
            return
        path = self.get_item_path(item)
        if not path or not os.path.exists(path):
            self.message_user("Not in the local cache or the sandbox : " + str(path), "ERROR")
            return
        self.open_path(path)

    def select_work_area(self, resource_uri):
        self.sandbox_pushButton.setChecked(True)
        self.reload(select_key=WORK_AREA + ":" + resource_uri)

    def checkout(self, item):
        resource = item.node if item.kind == RESOURCE else item.node.resource
        index = item.node.version if item.kind == VERSION else "last"
        try:
            if resource.get_work_area():
                self.message_user("A work area already exists for " + resource.uri + " : publish or trash it first",
                                  "ERROR")
                self.select_work_area(resource.uri)
                return None
            try:
                work_area = resource.checkout(index=index)
            except PulseResourceLocked as ex:
                if not self.confirm(str(ex) + "\nCheck out without the lock ? You won't be able to publish."):
                    self.message_user("Check out aborted")
                    return None
                work_area = resource.checkout(index=index, lock=False)
        except Exception as ex:
            self.show_exception(ex)
            return None
        self.message_user("Checked out in : " + work_area.directory)
        self.select_work_area(resource.uri)
        return work_area

    def checkout_version(self, item):
        versions = [version_label(v) for v in reversed(item.node.list_versions())]
        if not versions:
            self.message_user("No version to check out", "ERROR")
            return None
        choice, ok = self.ask_item("Check Out", "Version", versions)
        if not ok:
            return None
        version = item.node.get_commit(int(choice[len(pulse_cfg.DEFAULT_VERSION_PREFIX):]))
        return self.checkout(PulseItem(choice, VERSION, version))

    def set_lock(self, item, state):
        resource = item.node
        try:
            resource.db_read()
            stealing = state and resource.lock_state and resource.lock_user != self.connection.user_name
            if stealing and not self.confirm("Steal the lock from " + str(resource.lock_user) + " ?"):
                return
            resource.set_lock(state, steal=True)
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user(resource.uri + (" locked" if state else " unlocked"))
        self.style_resource_item(item)
        self.show_current_item_details()

    def set_omitted(self, item, state):
        if state and not self.confirm("Omit " + item.node.uri + " ? It won't be used as the last version anymore. "
                                      "The inputs already using it keep it."):
            return
        try:
            item.node.set_omitted(state)
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user(item.node.uri + (" omitted" if state else " restored"))
        self.reload()

    def download(self, item):
        try:
            if item.kind == PRODUCT:
                item.node.download(subpath=item.product)
            else:
                item.node.download()
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user("Downloaded : " + item.uri)
        self.reload()

    def remove_from_cache(self, item):
        try:
            item.node.remove_from_local_products()
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user("Removed from the local cache : " + item.node.uri)
        self.reload()

    def add_as_input(self, item):
        work_areas = self.project.list_work_areas()
        work_areas = [uri for uri in work_areas if uri != item.node.resource.uri]
        if not work_areas:
            self.message_user("No work area in the sandbox : check out a resource first", "ERROR")
            return
        target, ok = self.ask_item("Add Input", "Work area", work_areas)
        if not ok:
            return
        default_name = pulse_uri.default_input_name(item.uri)
        input_name, ok = self.ask_text("Add Input", "Input name", default_name)
        if not ok:
            return
        try:
            work_area = pulse.WorkArea(self.project, target).read()
            work_area.add_input(item.uri, input_name=input_name.strip() or None)
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user(item.uri + " added to the inputs of " + target)

    def publish(self, item):
        try:
            dialog = PublishWindow(self, item.node)
        except Exception as ex:
            self.show_exception(ex)
            return
        self.run_dialog(dialog)

    def edit_inputs(self, item):
        try:
            dialog = InputsWindow(self, item.node)
        except Exception as ex:
            self.show_exception(ex)
            return
        dialog.show()

    def edit_product_inputs(self, item):
        try:
            dialog = ProductInputsWindow(self, item.node, item.product)
        except Exception as ex:
            self.show_exception(ex)
            return
        self.run_dialog(dialog)

    def add_product(self, item):
        name, ok = self.ask_text("Add Product", "Product name", pulse_cfg.default_product)
        if not ok:
            return
        try:
            item.node.add_product(name.strip())
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user("Product added : " + name)
        self.reload(select_key=WORK_PRODUCT + ":" + item.node.resource.uri + "/" + name.strip())

    def remove_work_product(self, item):
        if not self.confirm("Remove the product " + item.product + " and its files from the work area ?"):
            return
        try:
            item.node.remove_product(item.product)
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user("Product removed : " + item.product)
        self.reload()

    def restore_products(self, item, source):
        try:
            if source == "template":
                item.node.restore_template_products()
            else:
                item.node.restore_products()
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user("Products restored from the " + source + " version")
        self.reload()

    def update_work_area(self, item):
        try:
            item.node.update()
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user(item.node.resource.uri + " updated to the last version")
        self.reload()

    def revert_work_area(self, item):
        if not self.confirm("Revert " + item.node.resource.uri + " ? The local changes will be lost."):
            return
        try:
            item.node.revert()
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user(item.node.resource.uri + " reverted")
        self.reload()

    def trash_work_area(self, item):
        options = ("Keep the work files in the trash directory", "Delete the files")
        choice, ok = self.ask_item("Trash", "Trash " + item.node.resource.uri + " :", list(options))
        if not ok:
            self.message_user("Trash aborted")
            return
        try:
            item.node.trash(no_backup=(choice == options[1]))
        except Exception as ex:
            self.show_exception(ex)
            return
        self.message_user(item.node.resource.uri + " trashed")
        self.reload()

    def closeEvent(self, event):
        try:
            self.settings.setValue('window size', self.size())
            self.settings.setValue('window position', self.pos())
            self.settings.setValue('current_project', self.project_comboBox.currentText())
            self.settings.setValue('filter_visible', self.filter_groupBox.isChecked())
        except Exception as ex:
            self.show_exception(ex)
        super(MainWindow, self).closeEvent(event)


def main():
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
