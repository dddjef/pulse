from pulse.exception import *


class PulseDatabase:
    def __init__(self, path="", username="", password="", settings=None):
        self.settings = settings
        self.path = path
        self.username = username
        self.password = password

    config_tables = {
        'Repository': [
            "adapter VARCHAR(255)",
            "login VARCHAR(255)",
            "password VARCHAR(255)",
            "settings LONGTEXT"
        ],
        'Project': [
            "created_by VARCHAR(255)"
        ]
    }

    # one table per entity type (the API class name), the uri is the primary key.
    # LONGTEXT columns hold json data.
    project_tables = {
        'Config': [
            "work_user_root VARCHAR(255)",
            "product_user_root VARCHAR(255)",
            "default_repository VARCHAR(255)",
            "use_linked_output_directory BOOLEAN",
            "use_linked_input_directories BOOLEAN",
            "expected_products LONGTEXT"
        ],
        'Resource': [
            "lock_state BOOLEAN",
            "lock_user VARCHAR(255)",
            "repository VARCHAR(255)",
            "resource_template VARCHAR(255)",
            "metas LONGTEXT",
            "expected_products LONGTEXT"
        ],
        'PublishedVersion': [
            "version INT",
            "files LONGTEXT",
            "comment VARCHAR(255)",
            "work_inputs LONGTEXT",
            "work_directories LONGTEXT",
            "product_directories LONGTEXT",
            "products_inputs LONGTEXT",
            "product_files LONGTEXT",
            "omitted BOOLEAN"
        ],
        'PendingVersion': [
            "user VARCHAR(255)"
        ],
        'Dependency': [
            "dependency VARCHAR(255)",
            "consumer VARCHAR(255)",
            "links LONGTEXT"
        ]
    }
    adapter_version = '0.0.1'

    def create_repository(self, name, adapter, login, password, settings):
        """register a new repository. Raise PulseDatabaseError if it already exists"""
        raise NotImplementedError

    def get_repositories(self):
        """return a dict {repository name: repository data dict}"""
        raise NotImplementedError

    def get_projects(self):
        """return the list of project names"""
        raise NotImplementedError

    def create_project(self, project_name):
        """create a new project. Raise PulseDatabaseError if it already exists"""
        raise NotImplementedError

    def delete_project(self, project_name):
        """delete a project and all its entities"""
        raise NotImplementedError

    def find_uris(self, project_name, entity_type, uri_pattern):
        """return the sorted list of uris matching a glob pattern (* and ?) for an entity type"""
        raise NotImplementedError

    def get_user_name(self):
        """return the current user name"""
        raise NotImplementedError

    def create(self, project_name, entity_type, uri, data_dict):
        """create an entity. Raise PulseDatabaseError if it already exists.
        Must be atomic : when two clients create the same entity, only one succeeds."""
        raise NotImplementedError

    def update(self, project_name, entity_type, uri, data_dict):
        """update some attributes of an entity. Raise PulseDatabaseMissingObject if it does not exist"""
        raise NotImplementedError

    def delete(self, project_name, entity_type, uri):
        """delete an entity. Raise PulseDatabaseMissingObject if it does not exist"""
        raise NotImplementedError

    def read(self, project_name, entity_type, uri):
        """return the entity data dict. Raise PulseDatabaseMissingObject if it does not exist"""
        raise NotImplementedError
