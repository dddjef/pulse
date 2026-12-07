"""
Created on 07 September 2020
@author: Jean Francois Sarazin
"""

import os
import glob
from pathlib import Path
from typing import FrozenSet, List
import pulse.file_utils as fu
import shutil
import time
import importlib.util
from pulse.exception import *
import pulse.config as cfg
import pulse.uri_standards as uri_standards
import tempfile
from datetime import datetime
import sys
import ctypes
import json
import getpass
import subprocess


def get_product_path(product, product_name):
    """
    return the directory of a product of a product.
    The work product of a local WorkArea is the work directory itself.
    """
    if product_name == cfg.work_product and isinstance(product, WorkArea):
        return product.directory
    return os.path.join(product.product_directory, product_name)


class OfflineDatabase:
    """
    database used by an offline connection : every call raises PulseOfflineError, so Pulse falls back on the
    local data (project settings registry, published versions metadata in the local cache)
    """
    def get_user_name(self):
        return getpass.getuser()

    def __getattr__(self, name):
        def offline(*args, **kwargs):
            raise PulseOfflineError("the database is not available offline (" + name + ")")
        return offline


def get_local_registry_path():
    """
    file where the projects settings are kept for offline sessions, by user.
    The PULSE_USER_DATA environment variable can override its directory.
    """
    root = os.environ.get("PULSE_USER_DATA") or os.path.join(os.path.expanduser("~"), ".pulse")
    return os.path.join(root, "projects.json")


class PulseDbObject:
    """
        abstract class for all objects which need to save persistent data
    """
    def __init__(self, project, uri):
        self.uri = uri
        """universal resource identifier - string"""
        self.project = project
        """the project this object rely to - Project"""
        self.metas = {}
        """Store custom attributes, passed to repository - dict"""
        self._storage_vars = []
        """list of attributes name saved in db - list"""

    def _db_update(self, attribute_list):
        """
            save selected attributes value to database

            :param: attribute_list: attributes name which will be saved to database
            :type: attribute_list: list
        """
        data = {k: self._storage_vars[k] for k in attribute_list}
        self.project.cnx.db.update(self.project.name, self.__class__.__name__, self.uri, data)

    def db_read(self):
        """
            read all object attributes from database.

            Will pass if the database have an attribute missing on the object.
            Returns ``None`` if nothing found.

            :return: PulseDbObject or None
            :rtype: PulseDbObject
        """
        data = self.project.cnx.db.read(self.project.name, self.__class__.__name__, self.uri)
        
        # Check data is valid
        if not data:
            return

        for k in data:
            if k not in self._storage_vars:
                continue
            self._storage_vars[k] = data[k]
        return self

    def db_create(self):
        """
            initialize the object in database

            use all the attributes lists in ._storage.vars and save them to the DB
            the key is the uri
            raise DbError if the object already exists
        """
        self.project.cnx.db.create(self.project.name, self.__class__.__name__, self.uri, self._storage_vars)


class LocalProduct:
    """
        abstract class for all local products
    """
    def __init__(self):
        pass

    @property
    def product_directory(self):
        return self.resource.get_products_directory(self.version)

    @property
    def pulse_product_data_file(self):
        if isinstance(self, WorkArea):
            pulse_data_dir = self.project.work_product_data_directory
        else:
            pulse_data_dir = self.project.commit_product_data_directory
        return os.path.normpath(os.path.join(pulse_data_dir, fu.uri_to_json_filename(self.uri)))

    def add_product_user(self, user_directory):
        """
        add a local resource or product as product's user

        :param user_directory: the resource path
        """
        fu.json_list_append(self.pulse_product_data_file, user_directory)

    def remove_product_user(self, user_directory):
        """
        remove the specified local resource or product from the product's user

        :param user_directory: the resource path
        """
        fu.json_list_remove(self.pulse_product_data_file, user_directory)

    def get_product_users(self):
        """
        return the list of local resources or product using this product

        :return: resources filepath list
        """
        return fu.json_list_get(self.pulse_product_data_file)

    def remove_missing_users(self):
        """
        unregister the users which don't exist anymore on disk (ie: a work area deleted by hand instead of being
        trashed), so they don't keep the product in the cache forever
        """
        for user in self.get_product_users():
            if not os.path.exists(user):
                self.remove_product_user(user)

    def get_unused_time(self):
        """
        return the time since the local product has not been used by any resource or product.
        Mainly used to purge local products from pulse's cache

        :return: time value
        """
        if not os.path.exists(self.product_directory):
            return -1
        users = self.get_product_users()
        if users:
            return -1
        if os.path.exists(self.pulse_product_data_file):
            return time.time() - os.path.getmtime(self.pulse_product_data_file) + 0.01
        else:
            return time.time() - os.path.getctime(self.product_directory)

    def init_local_product_data(self):
        if not os.path.exists(self.pulse_product_data_file):
            fu.json_list_init(self.pulse_product_data_file)
        # lock files
        fu.lock_directory_content(self.product_directory)


class PublishedVersion(PulseDbObject, LocalProduct):
    """
        Object created when a resource has been published to database
    """
    def __init__(self, resource, version):
        self.uri = resource.uri + "@" + str(version)
        PulseDbObject.__init__(self, resource.project, self.uri)
        self.resource = resource
        self._storage_vars = {
            'version': int(version),
            'files': {},
            'comment': "",
            'work_inputs': {},
            'work_directories': [],
            'product_directories': [],
            'products_inputs': {},
            'product_files': {},
            'products_origin': {},
            'from_template': None,
            'omitted': False
        }
        LocalProduct.__init__(self)
        self.directory = self.product_directory

    @property
    def version(self):
        return self._storage_vars["version"]

    @property
    def files(self):
        """
        work files of the version : {relative path: {"checksum": md5}}
        """
        return self._storage_vars["files"]

    @property
    def product_files(self):
        """
        products files of the version : {"/{product}/relative path": {"checksum": md5}}.
        Repository adapters can use the checksums to avoid storing the same file twice.
        """
        return self._storage_vars["product_files"]

    @property
    def products_origin(self):
        """
        the version which really produced each product : {product: version}. A product published unchanged
        keeps the version it comes from.
        """
        return self._storage_vars["products_origin"]

    @property
    def from_template(self):
        """
        for the version 0 : the template version it has been created from. None for a published version.
        """
        return self._storage_vars["from_template"]

    @property
    def omitted(self):
        """
        an omitted version is skipped when the last version is resolved (ie: a broken publish).
        It stays available for the inputs which already use it.
        """
        return self._storage_vars["omitted"]

    def set_omitted(self, state=True):
        """
        omit the version, or restore it with state=False
        """
        self._storage_vars["omitted"] = bool(state)
        self._db_update(["omitted"])
        if os.path.exists(self.local_metadata_file):
            data = fu.read_data(self.local_metadata_file)
            data["omitted"] = bool(state)
            fu.write_data(self.local_metadata_file, data)

    @property
    def comment(self):
        return self._storage_vars["comment"]

    @property
    def work_inputs(self):
        return self._storage_vars["work_inputs"]

    @property
    def work_directories(self):
        return self._storage_vars["work_directories"]

    @property
    def product_directories(self):
        return self._storage_vars["product_directories"]

    @property
    def products_inputs(self):
        """
        inputs of each product, with frozen versions : {product: {input name: product uri}}
        """
        return self._storage_vars["products_inputs"]

    @property
    def products(self):
        """
        names of the published products, the work included
        """
        products = {d.split("/")[1] for d in self.product_directories if d.count("/") == 1}
        return sorted(products | {cfg.work_product})

    @property
    def local_metadata_file(self):
        return os.path.join(os.path.dirname(self.project.commit_product_data_directory), "published_versions",
                            fu.uri_to_json_filename(self.uri))

    def init_local_product_data(self):
        """
        register the version in the local cache, and keep a copy of its database data to use it offline
        """
        LocalProduct.init_local_product_data(self)
        data = dict(self._storage_vars)
        data["repository"] = self.resource.repository
        fu.write_data(self.local_metadata_file, data)

    def read_local_metadata(self):
        """
        read the version data from the local cache copy. Raise PulseMissingNode if it's not in the local cache
        """
        if not os.path.exists(self.local_metadata_file):
            raise PulseMissingNode("not in the local cache : " + self.uri)
        data = fu.read_data(self.local_metadata_file)
        self.resource._storage_vars["repository"] = data.pop("repository", None)
        self._storage_vars.update(data)
        return self

    def _check_online(self):
        if getattr(self.project.cnx, "offline", False):
            raise PulseOfflineError("offline : can't download " + self.uri + ", it's not in the local cache")

    def get_inputs(self, product_name=cfg.work_product):
        """
        return the frozen inputs of a product : {input name: uri}
        """
        if product_name == cfg.work_product:
            return self.work_inputs
        return self.products_inputs.get(product_name, {})

    def create(self, files, work_directories, product_directories, comment, work_inputs, products_inputs=None,
               product_files=None, products_origin=None):
        self._storage_vars["files"] = files
        self._storage_vars["work_directories"] = work_directories
        self._storage_vars["product_directories"] = product_directories
        self._storage_vars["comment"] = comment
        self._storage_vars["work_inputs"] = work_inputs
        self._storage_vars["products_inputs"] = products_inputs or {}
        self._storage_vars["product_files"] = product_files or {}
        self._storage_vars["products_origin"] = products_origin or {}
        self.db_create()

    def get_dependencies(self):
        """
        return what this version uses : a list of {"uri": used product uri, "input_name", "product": the product
        of this version using it}
        """
        dependencies = []
        for product, inputs in [(cfg.work_product, self.work_inputs)] + sorted(self.products_inputs.items()):
            for input_name, uri in sorted(inputs.items()):
                dependencies.append({"uri": uri, "input_name": input_name, "product": product})
        return dependencies

    def get_consumers(self, product=None, recursive=False):
        """
        return the published versions using this version : a list of {"uri": consumer product uri,
        "input_name", "product": the product of this version it uses, "dependency": this version uri}

        :param product: only the consumers of this product
        :param recursive: also the consumers of the consumers. Every product of a version comes from its work,
            so the next levels follow all the products of the consuming versions.
        """
        db = self.project.cnx.db
        consumers = []
        seen = set()
        queue = [(self.uri, product)]
        while queue:
            dependency_uri, dependency_product = queue.pop(0)
            for entry_uri in db.find_uris(self.project.name, "Dependency", dependency_uri + "+*"):
                data = db.read(self.project.name, "Dependency", entry_uri)
                if data["dependency"] != dependency_uri:
                    continue
                # ignore the entries of an interrupted publish
                try:
                    db.read(self.project.name, "PublishedVersion", data["consumer"])
                except PulseDatabaseMissingObject:
                    continue
                for link in data["links"]:
                    if dependency_product and link["dependency_product"] != dependency_product:
                        continue
                    consumer = {
                        "uri": data["consumer"] + "/" + link["consumer_product"],
                        "input_name": link["input_name"],
                        "product": link["dependency_product"],
                        "dependency": dependency_uri
                    }
                    key = (consumer["uri"], consumer["input_name"], dependency_uri)
                    if key in seen:
                        continue
                    seen.add(key)
                    consumers.append(consumer)
                    if recursive and (data["consumer"], None) not in queue:
                        queue.append((data["consumer"], None))
        return consumers

    def link_product_inputs(self, product_name, resolve_conflict="error"):
        """
        rebuild the inputs directory of a local product : download its inputs if needed (recursively),
        link them, and register this version as their user.
        The links are not stored in the repository, they are rebuilt from the database.

        :param product: product name
        :param resolve_conflict: conflict strategy with local works, see download
        """
        inputs = self.get_inputs(product_name)
        if not inputs:
            return
        inputs_directory = os.path.join(self.product_directory, product_name, cfg.work_input_dir)
        for input_name, uri in inputs.items():
            dependency = self.project.get_published_version(uri)
            dependency_product_name = uri_standards.get_product_name(uri)
            if not dependency.is_local(dependency_product_name):
                dependency.download(resolve_conflict, subpath=dependency_product_name)
            if self.project.use_linked_input_directories:
                link = os.path.join(inputs_directory, uri_standards.uri_to_filename(input_name))
                if not os.path.lexists(link):
                    os.makedirs(inputs_directory, exist_ok=True)
                    fu.make_directory_link(link, os.path.join(dependency.product_directory, dependency_product_name))
            dependency.add_product_user(self.product_directory)

    def _release_product_inputs(self):
        """
        unregister this version as user of its products inputs
        """
        for inputs in [self.work_inputs] + list(self.products_inputs.values()):
            for uri in inputs.values():
                try:
                    dependency = self.project.get_published_version(uri)
                except PulseError:
                    continue
                if self.product_directory in dependency.get_product_users():
                    dependency.remove_product_user(self.product_directory)

    def _download_work(self, resolve_conflict):
        """
        download the work product to the local cache, read only, with its inputs
        """
        self._check_online()
        work_directory = os.path.join(self.product_directory, cfg.work_product)
        if self.project.resolve_local_product_conflict(self.uri, resolve_conflict):
            os.makedirs(work_directory, exist_ok=True)
            for rel_dir in self.work_directories:
                os.makedirs(os.path.normpath(os.path.join(work_directory, rel_dir[1:])), exist_ok=True)
            self.project.cnx.repositories[self.resource.repository].download_work(
                self.project.name, self.uri, work_directory)
            self.init_local_product_data()
            self.link_product_inputs(cfg.work_product, resolve_conflict)
        return self.product_directory

    def is_local(self, subpath=""):
        """
        check if the version exists in local products
        """
        return os.path.exists(os.path.join(self.product_directory, subpath))

    def remove_from_local_products(self):
        """
        remove the product from local pulse cache
        will raise a pulse error if the product is used by a resource
        will raise an error if the product's folder is locked by the filesystem
        """
        if len(self.get_product_users()) > 0:
            raise PulseError("Can't remove a product still in use")

        # test the folder can be moved
        if not fu.test_path_write_access(self.product_directory):
            raise PulseError("folder is in used by a process : " + self.product_directory)

        # make all files writable
        fu.lock_directory_content(self.product_directory, lock=False)

        # the inputs of this version are not used by it anymore
        self._release_product_inputs()

        shutil.rmtree(self.product_directory)

        # remove also the version directory if it's empty now
        version_dir = os.path.dirname(self.product_directory)
        if os.listdir(version_dir) in ([], [cfg.pulse_filename]):
            shutil.rmtree(version_dir)
            parent_dir = os.path.dirname(version_dir)
            if not os.listdir(parent_dir):
                shutil.rmtree(parent_dir)

        os.remove(self.pulse_product_data_file)

    def download(self, resolve_conflict="error", subpath="", destination_folder=None):
        """
        download the resource_version to local pulse cache if it doesn't already exists.
        Since the downloaded version could be currently worked by the user, this could
        raise a conflict. Pulse by default stop the process and raise an error.
        resolve conflict could be "error", "mine", and "theirs".
        :return: the local published version
        :param resolve_conflict: behaviour if there's already a local work product with the same uri
        :param subpath: only download a part of the commit
        :param destination_folder: download to a custom directory
        """
        # remove leading slash in subpath
        if subpath.startswith("/"):
            subpath = subpath[1:]

        if subpath == cfg.work_product and not destination_folder:
            return self._download_work(resolve_conflict)
        self._check_online()

        if not destination_folder:
            destination_folder = os.path.join(self.product_directory, subpath)

        if self.project.resolve_local_product_conflict(self.uri, resolve_conflict):
            # recreate the directory structure, relative to the downloaded subpath
            prefix = "/" + subpath.strip("/") if subpath else ""
            for rel_dir in self.product_directories:
                if prefix and not (rel_dir == prefix or rel_dir.startswith(prefix + "/")):
                    continue
                relative = rel_dir[len(prefix):].lstrip("/")
                abs_path = os.path.normpath(os.path.join(destination_folder, relative))

                if not os.path.exists(abs_path):
                    os.makedirs(abs_path)

            # download files. An empty product has nothing in the repository
            try:
                self.project.cnx.repositories[self.resource.repository].download_product(
                    self.project.name, self.uri, subpath=subpath, destination_folder=destination_folder)
            except PulseRepositoryError:
                if not subpath or "/" + subpath not in self.product_directories:
                    raise
            self.init_local_product_data()

            # rebuild the products inputs, only in the local cache
            if destination_folder == os.path.join(self.product_directory, subpath):
                for product_name in ([subpath] if subpath else self.products_inputs):
                    self.link_product_inputs(product_name, resolve_conflict)

        return self.product_directory


class WorkArea(LocalProduct):
    """
        Resource downloaded locally to be modified
    """
    def __init__(self, project, uri):
        self._uri = uri
        # TODO : Project.get_work_path(uri) should be created for this
        self.directory = project.get_sandbox_path(uri)
        self.products_inputs_file = os.path.join(self.directory, cfg.input_data_filename)
        self.project = project
        self._resource = None
        self.version = None
        self.data_file = os.path.join(self.project.work_data_directory, fu.uri_to_json_filename(self.resource.uri))
        self.input_directory = os.path.join(self.directory, cfg.work_input_dir)
        self.output_directory = os.path.join(self.directory, cfg.work_output_dir)
        LocalProduct.__init__(self)

    @property
    def uri(self):
        return uri_standards.edit(self._uri, {'version': self.version})

    @property
    def resource(self):
        if not self._resource:
            self._resource = self.project.get_resource(self.uri)
        return self._resource

    def _check_exists_in_user_workspace(self):
        if not os.path.exists(self.directory):
            raise PulseMissingNode("Missing work space : " + self.directory)

    def _get_trash_directory(self):
        date_time = datetime.now().strftime("%d%m%Y_%H%M%S")
        path = os.path.join(self.project.abs_work_user_root, self.project.name, "TRASH") + os.sep
        path += uri_standards.uri_to_filename(self.uri) + "-" + date_time
        index = 0
        path_base = path
        while os.path.exists(path):
            index += 1
            path = path_base + "_" + str(index)
        return path

    def _get_work_files(self):
        files_dict = {}
        excluded_path = [cfg.work_output_dir, cfg.work_input_dir]
        for root, dirs, files in fu.walk(self.directory):
            dirs[:] = [d for d in dirs if d not in excluded_path]
            for f in files:
                filepath = os.path.join(root, f)
                relative_path = filepath[len(self.directory):]
                files_dict[relative_path.replace(os.sep, "/")] = {"checksum": fu.md5(filepath)}
        return files_dict

    def get_inputs(self):
        """
        return a dict of inputs in the form
        {uri_input_name : {uri, resolved_uri}}

        :return: inputs dict
        """
        if not os.path.exists(self.products_inputs_file):
            return {}
        with open(self.products_inputs_file, "r") as read_file:
            return json.load(read_file)

    def get_input(self, input_name):
        """
        return the product used by the given input

        :return: Product
        """
        inputs = self.get_inputs()
        if input_name not in inputs:
            raise PulseError("input does not exist : " + input_name)

        uri = inputs[input_name]

        # a local work product matching the uri version, else the published version
        product = self.project.get_work_area(uri)
        if not product:
            product = self.project.get_published_version(uri)
        return product

    def add_input(self, uri, input_name=None, consider_work_area=False):
        """
        add a product to the work inputs list
        download it to local product if needed
        uri can be mutable (ie: anna-mdl.abc) or not (ie : anna-mdl.abc@4)
        if a mutable uri is given, the last version will be used

        :param input_name: the input name, it will be used to name the input directory. If not set, uri will be used
        :param uri: the product uri, can be mutable
        :param consider_work_area: if set to True, Pulse will look in local work product to add the input
        :return: return the product used for the input
        """
        if not uri_standards.is_valid(uri):
            raise PulseError("malformed uri : " + uri)

        if not input_name:
            input_name = uri_standards.default_input_name(uri)
        else:
            uri_standards.check_input_name(input_name)
        # two inputs can't share a directory : "a/b" and "a~b", or names differing only by case
        input_directory_name = uri_standards.uri_to_filename(input_name).lower()
        for existing in self.get_inputs():
            if existing != input_name and uri_standards.uri_to_filename(existing).lower() == input_directory_name:
                raise PulseError("input name " + input_name + " collides with the input " + existing)

        # abort if input already exists
        inputs = self.get_inputs()
        if input_name in inputs:
            raise PulseError("input already exists : " + input_name)

        # save input entry to disk
        inputs[input_name] = uri
        with open(self.products_inputs_file, "w") as write_file:
            json.dump(inputs, write_file, indent=4, sort_keys=True)

        try:
            return self.update_input(input_name, uri, consider_work_area)
        except Exception:
            # the input can't be resolved (ie: missing product, offline and not in the cache) : forget it
            inputs.pop(input_name)
            with open(self.products_inputs_file, "w") as write_file:
                json.dump(inputs, write_file, indent=4, sort_keys=True)
            raise

    def update_input(self, input_name, uri=None, consider_work_area=False, resolve_conflict="error"):
        """
        update a work input.
        the input name is an alias, used for creating linked directory in {work}/inputs/
        if no uri is set the last uri will be used to the last available product
        if the given uri is mutable, the last version will be used
        the new product is downloaded if needed
        the input directory link is redirected to the new product
        the product register the work as a new user
        resolve conflict strategy can be either : error, mine or theirs
        :param input_name: the input to update
        :param uri: if set, give a new uri for the input. If not, used the last registered uri
        :param consider_work_area: if set to True, update will look for local work product
        :param resolve_conflict: if the new product already exists as a local work, will give the resolve strategy
        :return: return the new product found for the input
        """
        # abort if input doesn't exist
        inputs = self.get_inputs()

        # raise an error if the input name doesn't exist
        if input_name not in inputs:
            raise PulseError("unknown input : " + input_name)

        old_uri = inputs[input_name]

        # if uri is not forced to a specific version, get the uri registered for this input as mutable
        if not uri:
            uri = uri_standards.edit(old_uri, {"version": None})

        # the uri subpath is the product, the link always targets a product root
        subpath = uri_standards.get_product_name(uri)
        # get the work version if needed
        work = None
        if consider_work_area:
            # check there is a work wih a valid subpath
            work_node = self.project.get_work_area(uri)
            if work_node and os.path.exists(get_product_path(work_node, subpath)):
                work = work_node

        # get the published product containing the product, and compare to work product version
        try:
            product = self.project.get_published_version(uri.split("/", 1)[0] + "/" + subpath)
        except PulseMissingNode:
            if not work:
                raise
            product = None
        if work and (not product or product.version < work.version):
            product = work
        elif product:
            # if it's a commit version, download it if it's not in the local cache yet
            # check there's no conflict with a local product
            if not product.is_local(subpath):
                product.download(resolve_conflict, subpath=subpath)
            if not os.path.exists(get_product_path(product, subpath)):
                product = None

        if not product:
            raise PulseMissingNode("No product found for :" + uri)

        # add a linked directory
        if self.project.use_linked_input_directories:
            if not os.path.exists(self.input_directory):
                os.makedirs(self.input_directory)

            input_link_directory = os.path.join(self.input_directory, uri_standards.uri_to_filename(input_name))

            fu.remove_directory_link(input_link_directory)
            fu.make_directory_link(input_link_directory, get_product_path(product, subpath))

        # updated input data entry to disk if needed
        new_uri = product.uri + "/" + subpath
        if new_uri != old_uri:
            inputs[input_name] = new_uri
            with open(self.products_inputs_file, "w") as write_file:
                json.dump(inputs, write_file, indent=4, sort_keys=True)

        product.add_product_user(self.directory)

        # follow the update in the products using this input
        for product_name, names in self.get_product_inputs().items():
            if input_name in names:
                self._link_product_inputs(product_name, names)

        return product

    def remove_input(self, input_name):
        """
        remove a product from inputs list

        :param input_name: input_name
        """
        inputs = self.get_inputs()
        if input_name not in inputs:
            raise PulseError("input does not exist : " + input_name)

        uri = inputs[input_name]
        inputs.pop(input_name, None)
        with open(self.products_inputs_file, "w") as write_file:
            json.dump(inputs, write_file, indent=4, sort_keys=True)

        product = self.project.get_work_area(uri)
        if not product:
            product = self.project.get_published_version(uri)

        product.remove_product_user(self.directory)

        # remove linked input directory
        input_directory = os.path.join(self.directory, cfg.work_input_dir, uri_standards.uri_to_filename(input_name))
        fu.remove_directory_link(input_directory)

        # the products can't use it anymore
        for product_name, names in self.get_product_inputs().items():
            if input_name in names:
                self.set_product_inputs(product_name, [n for n in names if n != input_name])

    @property
    def product_inputs_file(self):
        return os.path.join(self.directory, cfg.product_inputs_filename)

    def get_product_inputs(self):
        """
        return the inputs declared for each product of the work products : {product: [input names]}
        """
        if not os.path.exists(self.product_inputs_file):
            return {}
        return fu.read_data(self.product_inputs_file)

    def set_product_inputs(self, product=cfg.default_product, inputs=()):
        """
        declare which work inputs a product uses. By default a product has no input.
        Pulse links them in {product}/inputs/, with the same names as in the work inputs, so the
        relative paths written in the product files (ie: inputs/tex_ld/diffuse.png) stay valid once
        published and for its consumers. Pulse never reads the files : the declaration is given by the caller.

        :param product: product name, "main" by default
        :param inputs: list of work input names
        """
        uri_standards.check_product_name(product)
        work_inputs = self.get_inputs()
        for input_name in inputs:
            if input_name not in work_inputs:
                raise PulseError("not an input of the work : " + input_name)
        declarations = self.get_product_inputs()
        if inputs:
            declarations[product] = sorted(set(inputs))
        else:
            declarations.pop(product, None)
        fu.write_data(self.product_inputs_file, declarations)
        self._link_product_inputs(product, declarations.get(product, []))

    def add_product(self, product=cfg.default_product, inputs=None):
        """
        create a product in the work area (in output/{product}/) and return its directory.
        Calling it on an existing product is allowed : it returns its directory.
        Creating the directory by hand gives the same result, this method validates the name first.

        :param product: product name, "main" by default
        :param inputs: if given, the work inputs this product uses, see set_product_inputs
        :return: the product directory
        """
        uri_standards.check_product_name(product)
        for existing in self.get_products(include_empty=True):
            if existing != product and existing.lower() == product.lower():
                raise PulseError("product " + product + " collides with the product " + existing)
        directory = self.get_product_path(product)
        os.makedirs(directory, exist_ok=True)
        if inputs is not None:
            self.set_product_inputs(product, inputs)
        return directory

    def get_product_path(self, product=cfg.default_product):
        """
        return the directory of a product of the work area, without creating it.
        The work product is the work area directory itself.
        """
        return get_product_path(self, product)

    def remove_product(self, product):
        """
        remove a product from the work area : its files and its inputs declaration
        """
        uri_standards.check_product_name(product)
        if product in self.get_product_inputs():
            self.set_product_inputs(product, [])
        directory = self.get_product_path(product)
        if os.path.isdir(directory):
            shutil.rmtree(directory)

    def _get_input_target(self, input_name):
        uri = self.get_inputs()[input_name]
        return get_product_path(self.get_input(input_name), uri_standards.get_product_name(uri))

    def _link_product_inputs(self, product_name, input_names):
        """
        rebuild the links of a product inputs directory in the work products
        """
        inputs_directory = os.path.join(self.product_directory, product_name, cfg.work_input_dir)
        if os.path.isdir(inputs_directory):
            for name in os.listdir(inputs_directory):
                fu.remove_directory_link(os.path.join(inputs_directory, name))
            if not input_names:
                os.rmdir(inputs_directory)
                product_directory_path = os.path.dirname(inputs_directory)
                if not os.listdir(product_directory_path):
                    os.rmdir(product_directory_path)
        if not input_names or not self.project.use_linked_input_directories:
            return
        os.makedirs(inputs_directory, exist_ok=True)
        for input_name in input_names:
            fu.make_directory_link(os.path.join(inputs_directory, uri_standards.uri_to_filename(input_name)),
                                   self._get_input_target(input_name))

    def link_all_product_inputs(self):
        for product_name, names in self.get_product_inputs().items():
            self._link_product_inputs(product_name, names)

    def _get_product_files(self):
        """
        return the work products files, without the products inputs links : {relative path: {checksum}}
        """
        files = {}
        if not os.path.isdir(self.product_directory):
            return files
        for root, dirs, filenames in fu.walk(self.product_directory):
            if os.path.normpath(os.path.dirname(root)) == os.path.normpath(self.product_directory):
                dirs[:] = [d for d in dirs if d != cfg.work_input_dir]
            for filename in filenames:
                filepath = os.path.join(root, filename)
                relative_path = filepath[len(self.product_directory):].replace(os.sep, "/")
                files[relative_path] = {"checksum": fu.md5(filepath)}
        return files

    def _get_product_directories(self):
        return [d for d in fu.get_directory_list(self.product_directory)
                if not (len(d.split("/")) > 2 and d.split("/")[2] == cfg.work_input_dir)]

    def get_products(self, include_empty=False):
        """
        return the names of the products generated by the work area (the work product is not listed, it always
        exists). By default only the products holding files : the empty ones are not published.
        Raise a PulseError if a file is directly in the products directory, or a product name is invalid.

        :param include_empty: also list the products without file
        """
        product_names = []
        if not os.path.isdir(self.product_directory):
            return product_names
        files = self._get_product_files()
        for name in sorted(os.listdir(self.product_directory)):
            if not os.path.isdir(os.path.join(self.product_directory, name)):
                raise PulseError("products must be in a product directory (ie: output/"
                                 + cfg.default_product + "/), found : " + name)
            uri_standards.check_product_name(name)
            if name.lower() in [n.lower() for n in product_names]:
                raise PulseError("products names can't differ only by case : " + name)
            if include_empty or any(path.startswith("/" + name + "/") for path in files):
                product_names.append(name)
        return product_names

    def write(self):
        """
        write the work object to user workspace
        """
        # create work folder if needed
        if not os.path.exists(self.directory):
            os.makedirs(self.directory)

        # write data to json
        fu.write_data(self.data_file, {
            "version": self.version,
            "entity": self.resource.entity,
            "resource_type": self.resource.resource_type,
            "outputs": [],
            "work_files": self._get_work_files()
            })

        # create work product directory
        work_product_directory = self.resource.get_products_directory(self.version)
        os.makedirs(work_product_directory)

        # create junction point to the output directory if needed
        if self.project.use_linked_output_directory:
            work_output_path = os.path.join(self.directory, cfg.work_output_dir)

            # link work output directory to its current output product directory
            fu.make_directory_link(work_output_path, work_product_directory)

        # create input directory if needed
        if self.project.use_linked_input_directories:
            work_input_path = os.path.join(self.directory, cfg.work_input_dir)
            if not os.path.exists(work_input_path):
                os.makedirs(work_input_path)

        self.init_local_product_data()

    def read(self):
        """
        read the work data from user work space
        if the work doesn't exists in user work space, raise a pulse error

        :return: the updated work
        """
        if not os.path.exists(self.data_file):
            raise PulseError("work does not exists : " + self.directory)
        work_data = fu.read_data(self.data_file)
        self.version = work_data["version"]
        return self

    def publish(self, comment="", restore_template_products=False, keep_products=False, allow_incomplete=False,
                allow_template_content=False, allow_unchanged_products=False):
        """
        commit the work to the repository, and publish it to the database

        :param comment: a user comment string
        :param keep_products: the next version starts with a copy of the published products. By default it starts
            empty, WorkArea.restore_products can bring them back.
        :param restore_template_products: if the products are not kept, restore the template products
        :param allow_incomplete: publish even if a product is empty, or an expected product or file is missing
        :param allow_template_content: publish even if products files are still identical to the template files
            (ie: placeholders published on purpose so other departments can start)
        :param allow_unchanged_products: publish even if products are identical to the previous version (ie: the ld
            product is not generated again for a minor change of the hd one). Their origin version is kept.
        :return: the created commit object. Its unchanged_products attribute lists the products identical
            to the previous version, published with allow_unchanged_products
        """
        self._check_exists_in_user_workspace()
        # check current the user permission
        self.resource.db_read()
        if self.resource.user_needs_lock():
            raise PulseResourceLocked("resource is locked by another user : " + self.resource.lock_user)

        # check the work is up to date
        last_version = self.resource.get_last_version(include_omitted=True)
        expected_version = 1 if last_version is None else last_version + 1
        if not self.version == expected_version:
            raise PulseVersionConflict("Your version is deprecated, it should be based on " + str(last_version))

        # check the work status
        if not self.status():
            raise PulseError("no file change to commit")

        # check the products structure : only products directories
        product_names = self.get_products()
        problems = []
        if not allow_incomplete:
            empty_products = [p for p in self.get_products(include_empty=True) if p not in product_names]
            if empty_products:
                problems.append("empty products : " + ", ".join(empty_products))
            missing_products = [p for p in self.resource.expected_products if p not in product_names]
            if missing_products:
                problems.append("missing expected products : " + ", ".join(missing_products))
        if not (allow_incomplete and allow_template_content):
            template_files = self.resource.get_template_files()
            current_files = self._get_product_files()
            missing_files = sorted(f for f in template_files if f not in current_files
                                   and f.split("/")[1] in product_names)
            if missing_files and not allow_incomplete:
                problems.append("missing expected files : " + ", ".join(missing_files))
            if not allow_template_content:
                unchanged_files = sorted(f for f in template_files if f in current_files
                                         and current_files[f]["checksum"] == template_files[f]["checksum"])
                if unchanged_files:
                    raise PulseError("products files still identical to the template : " + ", ".join(unchanged_files)
                                     + " (use allow_template_content=True to publish them anyway)")
        if not allow_incomplete:
            if problems:
                raise PulseError("incomplete publish, " + " ; ".join(problems)
                                 + " (use allow_incomplete=True to publish anyway)")
        declarations = self.get_product_inputs()
        work_inputs = self.get_inputs()
        products_inputs = {
            product_name: {name: work_inputs[name] for name in names}
            for product_name, names in declarations.items() if product_name in product_names
        }
        product_files = self._get_product_files()
        unchanged_products = self._get_unchanged_products(product_files, product_names, products_inputs)
        if unchanged_products and not allow_unchanged_products:
            raise PulseError("products identical to the previous version : " + ", ".join(unchanged_products)
                             + " (use allow_unchanged_products=True to publish them anyway)")

        # check all inputs are registered
        for input_name, input_uri in self.get_inputs().items():
            try:
                self.project.get_published_version(input_uri)
            except PulseDatabaseMissingObject:
                raise PulseError("Input should be commit first : " + input_uri)

        # reserve the version. The creation is atomic : if two users publish the same version,
        # only one gets the reservation, and the other can't overwrite its files in the repository
        published_version = PublishedVersion(self.resource, self.version)
        self._reserve_version(published_version.uri)

        registered_dependencies = []
        try:
            # upload work files and products to the repository
            work_files = fu.get_file_list(self.directory, [cfg.work_output_dir, cfg.work_input_dir])
            self.project.cnx.repositories[self.resource.repository].upload_resource_commit(
                self.project.name,
                published_version.uri,
                self.directory,
                work_files,
                published_version.directory,
                product_files
            )

            # index the dependencies both ways, then register the version in the database, last : the version
            # exists only if everything succeeded
            self._register_dependencies(published_version.uri, work_inputs, products_inputs, registered_dependencies)
            published_version.create(
                files=self._get_work_files(),
                work_directories=fu.get_directory_list(self.directory, [cfg.work_output_dir, cfg.work_input_dir]),
                product_directories=self._get_product_directories(),
                comment=comment,
                work_inputs=work_inputs,
                products_inputs=products_inputs,
                product_files=product_files,
                products_origin=self._get_products_origin(product_names, unchanged_products)
            )
        except Exception:
            for dependency_uri in registered_dependencies:
                try:
                    self.project.cnx.db.delete(self.project.name, "Dependency", dependency_uri)
                except PulseDatabaseError:
                    pass
            raise
        finally:
            self.project.cnx.db.delete(self.project.name, "PendingVersion", published_version.uri)

        published_version.unchanged_products = unchanged_products

        # remove work product data
        os.remove(self.pulse_product_data_file)

        # increment the work and the products files
        self.version += 1
        self.write()

        # keep the products, or restore template products if needed and possible
        if keep_products:
            self._copy_products(published_version.product_directory)
        elif restore_template_products:
            try:
                self.restore_template_products()
            except PulseDatabaseMissingObject:
                pass

        # the next version keeps the products inputs declarations
        self.link_all_product_inputs()

        # the published version keeps the links of its published products only
        for product_name in declarations:
            if product_name not in products_inputs:
                inputs_directory = os.path.join(published_version.product_directory, product_name, cfg.work_input_dir)
                if os.path.isdir(inputs_directory):
                    for name in os.listdir(inputs_directory):
                        fu.remove_directory_link(os.path.join(inputs_directory, name))
                    fu.remove_empty_parents_directory(inputs_directory, [published_version.product_directory])
        for product_name in products_inputs:
            published_version.link_product_inputs(product_name)

        published_version.init_local_product_data()
        return published_version

    def _register_dependencies(self, consumer_uri, work_inputs, products_inputs, registered):
        """
        index the dependencies of a version in the database, one entry per (dependency version, consumer
        version), so the consumers of a version can be found. Each entry is created by the consumer publish only,
        so two publishes never write the same entry.
        """
        links = {}
        for product, inputs in [(cfg.work_product, work_inputs)] + sorted(products_inputs.items()):
            for input_name, uri in sorted(inputs.items()):
                dependency_version = uri.split("/", 1)[0]
                links.setdefault(dependency_version, []).append({
                    "consumer_product": product,
                    "input_name": input_name,
                    "dependency_product": uri_standards.get_product_name(uri)
                })
        db = self.project.cnx.db
        for dependency_version, dependency_links in links.items():
            entry_uri = dependency_version + "+" + consumer_uri
            data = {"dependency": dependency_version, "consumer": consumer_uri, "links": dependency_links}
            try:
                db.create(self.project.name, "Dependency", entry_uri, data)
            except PulseDatabaseError:
                # left by an interrupted publish of this version
                db.update(self.project.name, "Dependency", entry_uri, data)
            registered.append(entry_uri)

    def _get_previous_product_files(self):
        """
        return the products files of the previous version, the base of this work area
        """
        previous_version = self._get_previous_version()
        return dict(previous_version.product_files) if previous_version else {}

    def _get_previous_version(self):
        if not self.version or self.version < 1:
            return None
        try:
            return self.resource.get_commit(self.version - 1)
        except (PulseDatabaseMissingObject, PulseDatabaseError, PulseError):
            return None

    def _get_unchanged_products(self, product_files, product_names, products_inputs):
        """
        return the products identical to the previous version : same files, and same frozen inputs. A product
        exported again with the same bytes but another input version (ie: new textures behind inputs/) changed.
        """
        previous_version = self._get_previous_version()
        if not previous_version:
            return []
        unchanged = []
        for product in product_names:
            prefix = "/" + product + "/"
            current = {k: v for k, v in product_files.items() if k.startswith(prefix)}
            previous = {k: v for k, v in previous_version.product_files.items() if k.startswith(prefix)}
            same_inputs = products_inputs.get(product, {}) == previous_version.products_inputs.get(product, {})
            if current and current == previous and same_inputs:
                unchanged.append(product)
        return unchanged

    def _get_products_origin(self, product_names, unchanged_products):
        """
        return the version which really produced each product : this version, or for an unchanged product, the
        origin of the previous version product
        """
        previous_origin = {}
        if unchanged_products:
            previous_origin = self.resource.get_commit(self.version - 1).products_origin
        return {product: previous_origin.get(product, self.version - 1) if product in unchanged_products
                else self.version for product in product_names}

    def restore_products(self, products=None, version="last"):
        """
        restore products of a published version of the resource in the work area (ie: after a publish which emptied
        the products). The restored files overwrite the work area ones.

        :param products: list of product names, all the version products by default
        :param version: the version to restore from, the last one by default
        :return: the list of restored products
        """
        source = self.resource.get_commit(version)
        available = [p for p in source.products if p != cfg.work_product]
        products = available if products is None else list(products)
        for product in products:
            if product not in available:
                raise PulseError("no product " + product + " in " + source.uri)
        for product in products:
            source.download(destination_folder=os.path.join(self.product_directory, product), subpath=product,
                            resolve_conflict="theirs")
        fu.lock_directory_content(self.product_directory, lock=False)
        self.link_all_product_inputs()
        return products

    def _copy_products(self, source_directory):
        """
        copy the products of a version in the work area products, without their inputs links
        """
        if not os.path.isdir(source_directory):
            return
        for product in os.listdir(source_directory):
            source = os.path.join(source_directory, product)
            if not os.path.isdir(source):
                continue
            shutil.copytree(
                source,
                os.path.join(self.product_directory, product),
                ignore=lambda directory, names: [cfg.work_input_dir] if directory == source else [],
                dirs_exist_ok=True
            )
        fu.lock_directory_content(self.product_directory, lock=False)

    def _reserve_version(self, version_uri):
        """
        atomically reserve a version before publishing it.
        A reservation left by an interrupted publish of the same user can be taken over.
        """
        db = self.project.cnx.db
        user = self.project.cnx.user_name
        try:
            db.create(self.project.name, "PendingVersion", version_uri, {"user": user})
        except PulseDatabaseError:
            try:
                owner = db.read(self.project.name, "PendingVersion", version_uri)["user"]
            except PulseDatabaseMissingObject:
                raise PulseVersionConflict("version just published by someone else : " + version_uri)
            if owner != user:
                raise PulseVersionConflict(version_uri + " is being published by " + str(owner))
        # someone may have published this version between our checks and the reservation
        try:
            db.read(self.project.name, "PublishedVersion", version_uri)
        except PulseDatabaseMissingObject:
            return
        db.delete(self.project.name, "PendingVersion", version_uri)
        raise PulseVersionConflict("version just published by someone else : " + version_uri)

    def restore_template_products(self):
        if self.resource.entity != cfg.template_name:

            source_resource = self.resource.get_template()

            # If resource not found, or without version, raise missing
            if not source_resource or source_resource.get_last_version() is None:
                raise PulseDatabaseMissingObject(f"No template version found for " + self.resource.resource_type)

            self.trash_products_content()

            source_commit = source_resource.get_commit("last")

            source_commit.download(destination_folder=self.product_directory, resolve_conflict="theirs")
            fu.lock_directory_content(self.product_directory, lock=False)
            fu.apply_naming_tokens(self.product_directory, self.resource.naming_values)

    def revert(self):
        """
        revert local changes to the work and its product directory

        :return: True on success
        """
        # trash the current content
        self.trash(no_backup=True)
        # checkout the last work commit version
        self.resource.checkout(index=self.version - 1)
        return True

    def update(self, force=False):
        """
        update local work copy to the last resource commit
        fails if there's some local changes

        :return: True on success
        """
        # test there's no changes that could be lost
        if not force:
            if self.status():
                raise PulseError("local changes detected, you should commit or revert your work first")
        # delete the work
        self.trash(no_backup=True)
        # checkout the last resource commit version
        self.resource.checkout()
        return True

    def trash_products_content(self):
        """
        remove the work product content from user workspace

        :return: True on success
        """
        # abort if products directory is empty
        if not os.listdir(self.product_directory):
            return

        # test the product directory is movable
        if os.path.exists(self.product_directory) and not fu.test_path_write_access(self.product_directory):
            raise PulseError("Aborted. Can't move folder " + self.product_directory)

        # create the trash work directory
        trash_directory = self._get_trash_directory()
        if not os.path.exists(trash_directory):
            os.makedirs(trash_directory)

        # move work product directory
        shutil.move(self.product_directory,  os.path.join(trash_directory, "PRODUCTS"))

        # recreate an empty directory
        os.makedirs(self.product_directory)

        # create junction point to the output directory if needed
        if self.project.use_linked_output_directory:
            work_output_path = os.path.join(self.directory, cfg.work_output_dir)

            # link work output directory to its current output product directory
            fu.make_directory_link(work_output_path, self.product_directory)

    def trash(self, no_backup=False):
        """
        remove the work from user workspace

        :param no_backup: if False, the work folder is moved to trash directory. If True, it is removed from disk
        :return: True on success
        """
        self._check_exists_in_user_workspace()
        # test the work and products folder are movable
        for path in [self.directory, self.product_directory]:
            if os.path.exists(path) and not fu.test_path_write_access(path):
                raise PulseError("Aborted. Can't move folder " + path)

        # unregister from products
        for input_name, uri in self.get_inputs().items():
            input_product = self.project.get_published_version(uri)
            if os.path.exists(input_product.product_directory):
                input_product.remove_product_user(self.directory)

        # release the lock held by the user
        try:
            resource = self.resource
            resource.db_read()
            if resource.lock_state and resource.lock_user == self.project.cnx.user_name:
                resource.set_lock(False)
        except PulseDatabaseError:
            pass

        # create the trash work directory
        trash_directory = self._get_trash_directory()
        os.makedirs(trash_directory)

        # remove work output link
        if os.path.exists(self.output_directory):
            try:
                os.remove(self.output_directory)
            # if someone has created a output folder manually, it will raise an error
            except (PermissionError, IsADirectoryError):
                pass

        # move work product directory
        shutil.move(self.product_directory,  os.path.join(trash_directory, "PRODUCTS"))

        # move work files
        shutil.move(self.directory, trash_directory + "/work")

        if no_backup:
            shutil.rmtree(trash_directory)

        # remove work data file
        os.remove(self.data_file)
        os.remove(self.pulse_product_data_file)

        return True

    def status(self):
        """
        return the work files changes since last commit. Based on the files modification date time

        :return: a list a tuple with the filepath and the edit type (edited, removed, added)
        """

        diff = fu.compare_directory_content(
            fu.get_file_list(self.directory, [cfg.work_output_dir, cfg.work_input_dir]),
            fu.read_data(self.data_file)["work_files"]
        )

        # products files added or edited since the previous version. A version starts with empty products, so a
        # missing product file is not a change
        products_diff = fu.compare_directory_content(self._get_product_files(), self._get_previous_product_files())
        for relative_path, change in products_diff.items():
            if change != "removed":
                diff["product-" + relative_path] = change
        return diff


class Resource(PulseDbObject):
    """
        a project's resource. A resource is meant to generate products, and use products from other resources
    """
    def __init__(self, project, entity, resource_type):
        PulseDbObject.__init__(
            self,
            project,
            uri_standards.convert_from_dict({"entity": entity, "resource_type": resource_type})
        )
        self._entity = entity
        self._resource_type = resource_type
        self.sandbox_path = project.get_sandbox_path(self.uri)
        self._storage_vars = {
            'lock_state': False,
            'lock_user': '',
            'repository': None,
            'resource_template': None,
            'metas': {}
        }

    @property
    def lock_state(self):
        return self._storage_vars["lock_state"]

    @property
    def lock_user(self):
        return self._storage_vars["lock_user"]

    def list_versions(self):
        """
        return the sorted list of published version numbers of this resource
        """
        uris = self.project.list_published_versions(uri_pattern=(self.uri + "@*"))
        versions = []
        for uri in uris:
            uri_dict = uri_standards.convert_to_dict(uri)
            # the pattern is a glob : double check it's really this resource
            if uri_standards.convert_from_dict({"entity": uri_dict["entity"],
                                                "resource_type": uri_dict["resource_type"]}) != self.uri:
                continue
            versions.append(int(uri_dict["version"]))
        return sorted(versions)

    def get_last_version(self, product_name=None, include_omitted=False):
        """
        return the last published version number, None if there's no version. The version 0 is created from the
        template with the resource : it means nothing has been published yet.
        Omitted versions are skipped, unless include_omitted is True (ie: to number a new version).
        If a product is given, return the last version containing it.
        """
        versions = self.list_versions()
        if include_omitted:
            return versions[-1] if versions else None
        for version in reversed(versions):
            commit = self.get_commit(version)
            if commit.omitted:
                continue
            if product_name and product_name != cfg.work_product and product_name not in commit.products:
                continue
            return version
        return None

    def get_template(self):
        """
        return the template of the resource : the resource it was created from if it's a template
        (_template-{type}), else the project template of its resource type. None for a template, or if there's
        no template. A source resource which is not a template only gives the starting work files.
        """
        if self.entity == cfg.template_name:
            return None
        if self.resource_template:
            source = self.project.get_resource(self.resource_template)
            if source and source.entity == cfg.template_name:
                return source
        return self.project.get_template(self.resource_type)

    @property
    def naming_values(self):
        """
        values of the naming tokens for this resource : {"__entity__": "anna", "__type__": "rig"}
        """
        return {token: getattr(self, attribute) for token, attribute in cfg.naming_tokens.items()}

    def get_template_version(self):
        """
        return the last version of the resource template, None if there's no template or no template version
        """
        template = self.get_template()
        if not template:
            return None
        last_version = template.get_last_version()
        if last_version is None:
            return None
        return template.get_commit(last_version)

    @property
    def expected_products(self):
        """
        the products a publish must contain : the products of the last version of the resource template.
        Publishing a new template version changes them for all the resources using it, existing ones included.
        """
        template_version = self.get_template_version()
        if not template_version:
            return []
        return [p for p in template_version.products if p != cfg.work_product]

    def get_template_files(self):
        """
        return the products files of the resource template, named for this resource (naming tokens replaced) :
        {"/{product}/relative path": {"checksum": md5}}. They are the files a publish must contain, and a file
        still identical to its template file has not been made for the resource yet.
        """
        template_version = self.get_template_version()
        if not template_version:
            return {}
        values = self.naming_values
        return {fu.replace_tokens(path, values): data for path, data in template_version.product_files.items()}

    @property
    def resource_type(self):
        return self._resource_type

    @property
    def entity(self):
        return self._entity

    @property
    def repository(self):
        return self._storage_vars["repository"]

    @property
    def resource_template(self):
        return self._storage_vars["resource_template"]

    def create(self, repository, template_uri):
        self._storage_vars["repository"] = repository
        self._storage_vars["resource_template"] = template_uri
        self.db_create()

    def publish_from_template(self):
        """
        create the version 0 of the resource from the last version of its template : its work files and products,
        named for the resource. The products can be used as inputs right away (ie: a placeholder rig, so the
        animation can start), and the first checkout starts from it. Return None if there's no template.
        """
        template_version = self.get_template_version()
        if not template_version:
            return None
        values = self.naming_values
        published_version = PublishedVersion(self, 0)
        repository = self.project.cnx.repositories[template_version.resource.repository]
        with tempfile.TemporaryDirectory() as temp_directory:
            work_directory = os.path.join(temp_directory, "work")
            products_directory = os.path.join(temp_directory, "products")
            os.makedirs(work_directory)
            repository.download_work(self.project.name, template_version.uri, work_directory)
            for rel_dir in template_version.work_directories:
                os.makedirs(os.path.join(work_directory, rel_dir[1:]), exist_ok=True)
            template_version.download(destination_folder=products_directory, resolve_conflict="theirs")
            fu.lock_directory_content(temp_directory, lock=False)
            fu.apply_naming_tokens(work_directory, values)
            fu.apply_naming_tokens(products_directory, values)

            work_files = fu.get_file_list(work_directory)
            product_files = fu.get_file_list(products_directory)
            self.project.cnx.repositories[self.repository].upload_resource_commit(
                self.project.name, published_version.uri, work_directory, work_files, products_directory,
                product_files)
            product_directories = fu.get_directory_list(products_directory)
            work_directories = fu.get_directory_list(work_directory)

        products_inputs = {fu.replace_tokens(product, values): inputs
                           for product, inputs in template_version.products_inputs.items()}
        products = {d.split("/")[1] for d in product_directories if d.count("/") == 1}
        dependencies = []
        WorkArea._register_dependencies(self, published_version.uri, template_version.work_inputs, products_inputs,
                                        dependencies)
        published_version._storage_vars["from_template"] = template_version.uri
        published_version.create(
            files=work_files,
            work_directories=work_directories,
            product_directories=product_directories,
            comment="created from " + template_version.uri,
            work_inputs=template_version.work_inputs,
            products_inputs=products_inputs,
            product_files=product_files,
            products_origin={product: 0 for product in products}
        )
        return published_version

    def get_products_directory(self, version_index):
        """
        return products filepath of the given resource version

        :param version_index: integer
        :return: string
        """
        version = str(version_index).zfill(cfg.DEFAULT_VERSION_PADDING)
        path = os.path.join(
            self.project.abs_product_user_root,
            self.project.name,
            self.uri,
            cfg.DEFAULT_VERSION_PREFIX + version
        )
        return path

    def user_needs_lock(self, user=None):
        """
        return if the given user needs to get the resource lock to modify it
        if no user is specified, the current connexion user will be used

        :param user: string
        :return: boolean
        """
        if not user:
            user = self.project.cnx.user_name
        return self.lock_state and self.lock_user != user

    def get_index(self, version_name):
        """
        given an index or a tag, return the corresponding version number.
        accepted tag : "last"

        :param version_name: string or integer
        :return: integer
        """
        try:
            instance_type = basestring
        except NameError:
            instance_type = str
        if isinstance(version_name, instance_type):
            if version_name == "last":
                last_version = self.get_last_version()
                if last_version is None:
                    raise PulseMissingNode("no published version for " + self.uri)
                return last_version
            else:
                try:
                    return int(version_name)
                except ValueError:
                    raise PulseError("unsupported version name")
        return version_name

    def get_commit(self, version):
        """
        get the commit object from the given version number

        :param version: integer
        :return: Commit
        """
        return PublishedVersion(self, self.get_index(version)).db_read()

    def get_work_area(self):
        """
        get the WorkArea object associated to the resource.
        IF there's no current work in user work space, return None

        :return:
        """
        try:
            return WorkArea(self.project, self.uri).read()
        except PulseError:
            return None

    def checkout(self, index="last", restore_products="auto", resolve_conflict="error", lock=True):
        """
        Download the resource work files in the user work space.
        Download related dependencies if they are not available in user products space
        If the incoming work have input product, those product can be in conflict with local product, by default the
        checkout process will fail with no consequence.
        :param restore_products: could be : auto (default), none, template, or last. "auto" restores the products
            only from the template content : the version 0, or the template for a resource without version 0.
            "last" restores the products of the checked out version. WorkArea.restore_products can restore them
            later.
        :param lock: lock the resource for the current user (default). Raise PulseResourceLocked if someone
            else holds the lock.
        To checkout in another place than the user sandbox (ie: a publishing tool), use Project.set_local_roots
        :param index: the commit index to checkout. If not set, the last one will be used
        :param resolve_conflict: can be "error", "mine", or "theirs" depending how Pulse should resolve the conflict.
        """
        if not os.path.exists(self.project.abs_work_user_root):
            self.project.initialize_sandbox()

        work = WorkArea(self.project, self.uri)

        # abort checkout if the work already exists in user sandbox, just rebuild its data
        if os.path.exists(work.data_file):
            return WorkArea(self.project, self.uri).read()

        destination_folder = work.directory

        if lock:
            self.db_read()
            if self.user_needs_lock():
                raise PulseResourceLocked("resource is locked by " + self.lock_user + " : " + self.uri)
            self.set_lock(True)

        # create the work object, numbered after all versions, omitted ones included
        last_version = self.get_last_version(include_omitted=True)
        work.version = 1 if last_version is None else last_version + 1
        source_resource = None
        source_commit = None

        # if it's an initial checkout, try to get data from source resource or template. Else, create empty folders
        if last_version is None:
            # if a source resource is given, get its template
            if self.resource_template:
                source_resource = self.project.get_resource(self.resource_template)
                source_commit = source_resource.get_commit("last")
            else:
                # try to find a template
                try:
                    if self.entity != cfg.template_name:

                        source_resource = self.project.get_template(self.resource_type)
                        
                        # If resource not found, raise missing
                        if not source_resource:
                            raise PulseDatabaseMissingObject(f"Database object not found.")
                        
                        source_commit = source_resource.get_commit("last")
                except (PulseDatabaseMissingObject, PulseMissingNode):
                    # no template, or a template without version
                    source_resource = None
                    source_commit = None

        # else get the resource commit
        elif index == "last" and self.get_last_version() is None:
            # every version is omitted : start from an empty work
            source_resource = None
        else:
            source_resource = self
            source_commit = self.get_commit(index)

        # if no source has been found, just create empty work folder
        if not source_commit:
            os.makedirs(destination_folder)
        else:
            # test for local work product in conflict with incoming work input product
            for input_name, uri in source_commit.work_inputs.items():
                self.project.resolve_local_product_conflict(uri, resolve_conflict)

            # create the directory structure
            for rel_dir in source_commit.work_directories:
                absolute_dir = os.path.join(work.directory, rel_dir[1:])
                if not os.path.exists(absolute_dir):
                    os.makedirs(absolute_dir)

            self.project.cnx.repositories[source_resource.repository].download_work(
                self.project.name, source_commit.uri, destination_folder)
            if source_resource is not self:
                fu.apply_naming_tokens(destination_folder, self.naming_values)

        work.write()
        # recreate last commit products from known template or from last commit
        if restore_products == "auto":
            if source_resource is not self:
                restore_products = "template"
            elif source_commit and source_commit.version == 0:
                restore_products = "last"
            else:
                restore_products = "none"
        if restore_products == "last" and source_resource is not self:
            # first checkout : no previous version of this resource, restore the template products
            restore_products = "template"
        if restore_products == "template":
            try:
                work.restore_template_products()
            except PulseDatabaseMissingObject:
                pass
        elif restore_products == "last" and source_commit and source_resource is self:
            source_commit.download(destination_folder=work.product_directory)
            fu.lock_directory_content(work.product_directory, lock=False)

        # download requested input products if needed
        for input_name, input_uri in work.get_inputs().items():
            work.update_input(input_name, uri=input_uri, resolve_conflict=resolve_conflict)
        work.link_all_product_inputs()

        return work

    def set_lock(self, state, user=None, steal=False):
        """
        change the lock state, and the lock user.
        raise a pulse error if the resource is already locked by someone else, except the steal argument is True.

        :param state: boolean
        :param user: string
        :param steal: boolean
        """
        # abort if the resource is locked by someone else and the user doesn't want to steal the lock
        if not steal:
            self.db_read()
            if self.user_needs_lock(user):
                return

        self._storage_vars['lock_state'] = state
        if not user:
            self._storage_vars['lock_user'] = self.project.cnx.user_name
        else:
            self._storage_vars['lock_user'] = user
        self._db_update(['lock_user', 'lock_state'])

    def set_repository(self, new_repository):
        """
        move the resource to another repository.

        :param new_repository: Repository
        """
        if self.repository == new_repository:
            raise PulseError("the destination repository have to be different as current one :" + new_repository)

        if self.user_needs_lock():
            raise PulseError("you can't move a resource locked by another user :" + self.lock_user)

        # lock the resource to prevent concurrent commit
        lock_state = self.lock_state
        lock_user = self.lock_user
        self.set_lock(True, self.project.cnx.user_name + "_set_repo", steal=True)

        temp_directory = tempfile.mkdtemp()
        if new_repository not in self.project.cnx.repositories:
            raise PulseError("unknown repository : " + new_repository)
        self.project.cnx.repositories[self.repository].download_resource(
            self.project.name,
            self.uri,
            temp_directory
        )
        self.project.cnx.repositories[new_repository].upload_resource(
            self.project.name,
            self.uri,
            temp_directory
        )
        self.project.cnx.repositories[self.repository].remove_resource(self.project.name, self.uri)
        self._storage_vars['repository'] = new_repository
        self.set_lock(lock_state, lock_user, steal=True)
        self._db_update(['repository'])


class Project(PulseDbObject):
    """
        a Pulse project, containing resources and a configuration
    """
    def __init__(self, connection, project_name):
        self.cnx = connection
        self.name = project_name

        PulseDbObject.__init__(self, self, "config")
        self._storage_vars = {
            "work_user_root": None,
            "product_user_root": None,
            "default_repository": None,
            "use_linked_output_directory": True,
            "use_linked_input_directories": True
        }
        self._abs_work_user_root = ""
        self._abs_product_user_root = ""

    @property
    def abs_work_user_root(self):
        return self._abs_work_user_root

    @property
    def abs_product_user_root(self):
        return self._abs_product_user_root

    @property
    def work_user_root(self):
        return self._storage_vars["work_user_root"]

    @property
    def product_user_root(self):
        return self._storage_vars["product_user_root"]

    @property
    def default_repository(self):
        return self._storage_vars["default_repository"]

    @property
    def use_linked_output_directory(self):
        return self._storage_vars["use_linked_output_directory"]

    @property
    def use_linked_input_directories(self):
        return self._storage_vars["use_linked_input_directories"]

    def _update_local_roots_path(self):
        self._abs_work_user_root = os.path.expandvars(self.work_user_root)
        self._abs_product_user_root = os.path.expandvars(self.product_user_root)

    def set_local_roots(self, work_user_root=None, product_user_root=None):
        """
        override the local work and product roots of this project instance only (nothing is saved).
        Useful for tools working in their own sandbox, like a publishing tool updating many resources.
        Environment variables are expanded.

        :param work_user_root: string
        :param product_user_root: string
        """
        if work_user_root:
            self._abs_work_user_root = os.path.expandvars(work_user_root)
        if product_user_root:
            self._abs_product_user_root = os.path.expandvars(product_user_root)

    def get_sandbox_path(self, uri):
        return os.path.join(self.abs_work_user_root, self.name, uri)

    def create(self,
               default_repository,
               work_user_root,
               product_user_root,
               use_linked_output_directory,
               use_linked_input_directories):
        """
        initialize the project configuration and save it to database
        """
        self._storage_vars['default_repository'] = default_repository
        self._storage_vars['work_user_root'] = work_user_root
        self._storage_vars['product_user_root'] = product_user_root
        self._storage_vars['use_linked_output_directory'] = use_linked_output_directory
        self._storage_vars['use_linked_input_directories'] = use_linked_input_directories
        self.db_create()
        self._update_local_roots_path()

    def get_template(self, resource_type):
        """
        get the template resource associated with the resource type
        :return: a pulse resource
        """
        uri = uri_standards.convert_from_dict({"entity": cfg.template_name, "resource_type": resource_type})
        return self.get_resource(uri)

    def get_work_area(self, uri_string):
        uri_dict = uri_standards.convert_to_dict(uri_string)
        resource = Resource(self, uri_dict['entity'], uri_dict['resource_type'])
        work = resource.get_work_area()
        if not work:
            return
        if not uri_dict["version"]:
            return work
        if str(work.version) == uri_dict["version"]:
            return work
        return

    def get_published_version(self, uri_string):
        """
        return the resource version corresponding of the given uri
        @last or no version return the last version, containing the product if the uri gives one
        raise a PulseError if the uri is not found in the project
        :param uri_string: a pulse product uri
        :return: PublishedVersion
        """

        product_name = uri_standards.get_explicit_product_name(uri_string)
        uri_string = uri_string.split("/", 1)[0]
        uri_dict = uri_standards.convert_to_dict(uri_string)
        resource = Resource(self, uri_dict['entity'], uri_dict['resource_type'])
        try:
            resource.db_read()
        except PulseOfflineError:
            return self._get_local_published_version(resource, uri_dict['version'], product_name)

        if not uri_dict['version'] or uri_dict['version'] == "last":
            last_version = resource.get_last_version(product_name)
            if last_version is None:
                raise PulseMissingNode("No published version found for :" + uri_string)
            return resource.get_commit(last_version)

        else:
            index = resource.get_index(uri_dict['version'])
            return resource.get_commit(index)

    def _get_local_published_version(self, resource, version, product_name):
        """
        offline : return a published version from the local cache. Without version, the last local version
        containing the product, in the local cache.
        """
        if version and version != "last":
            return PublishedVersion(resource, int(version)).read_local_metadata()
        directory = os.path.join(os.path.dirname(self.commit_product_data_directory), "published_versions")
        versions = []
        for path in glob.glob(os.path.join(directory, fu.uri_to_json_filename(resource.uri + "@*"))):
            uri = fu.json_filename_to_uri(os.path.basename(path))
            if uri.split("@")[0] == resource.uri:
                versions.append(int(uri.split("@")[1]))
        for local_version in sorted(versions, reverse=True):
            published_version = PublishedVersion(resource, local_version).read_local_metadata()
            if published_version.omitted:
                continue
            if product_name and not published_version.is_local(product_name):
                continue
            return published_version
        raise PulseMissingNode("offline : no version of " + resource.uri + " in the local cache")

    def list_published_versions(self, uri_pattern="*", local_only=False):
        """
        return a product objects list matching the uri pattern.
        The pattern should be in the glob search type

        :param uri_pattern: string
        :param local_only: look only for version in user space
        :return: uri list
        """
        if local_only:
            if not os.path.exists(self.commit_product_data_directory):
                return []
            path_list = glob.glob(os.path.join(self.commit_product_data_directory, uri_pattern) + ".json")
            file_list = [os.path.basename(x) for x in path_list]
            return sorted(fu.json_filename_to_uri(filename) for filename in file_list)

        return self.cnx.db.find_uris(self.name, "PublishedVersion", uri_pattern)

    def list_work_areas(self, uri_pattern="*"):
        """
        return the list of work resource in user sandbox
        :return: uri list
        """
        if not os.path.exists(self.work_data_directory):
            return []
        path_list = glob.glob(os.path.join(self.work_data_directory, uri_pattern) + ".json")
        file_list = [os.path.basename(x) for x in path_list]
        return sorted(fu.json_filename_to_uri(filename) for filename in file_list)

    def purge_unused_local_products(self, unused_days=0, resource_filter=None, dry_mode=False):
        """
        remove unused products from the user product space, based on a unused time

        :param unused_days: for how many days this products have not been used by the user
        :param resource_filter: affect only products with the uri starting by the given string
        :param dry_mode: do not delete the unused products
        :return: purge products list
        """
        purged_products = []
        # removing a version can free the versions it used : repeat until nothing is purged
        while True:
            purged_this_pass = []
            for uri in self.list_published_versions(local_only=True):
                if uri in purged_products:
                    continue
                if resource_filter:
                    if not uri.startswith(resource_filter.uri):
                        continue

                product = self.get_published_version(uri)
                if not dry_mode:
                    product.remove_missing_users()
                if product.get_unused_time() > (unused_days*86400):
                    purged_this_pass.append(product.uri)
                    if not dry_mode:
                        product.remove_from_local_products()
            purged_products += purged_this_pass
            if not purged_this_pass or dry_mode:
                return purged_products

    @property
    def work_directory(self):
        return os.path.join(self.abs_work_user_root, self.name)

    @property
    def work_data_directory(self):
        return os.path.join(self.work_directory, cfg.pulse_data_dir, "works")

    @property
    def commit_product_data_directory(self):
        product_root = os.path.join(self.abs_product_user_root, self.name)
        return os.path.join(product_root, cfg.pulse_data_dir, "commit_products")

    @property
    def work_product_data_directory(self):
        product_root = os.path.join(self.abs_product_user_root, self.name)
        return os.path.join(product_root, cfg.pulse_data_dir, "work_products")

    def init_from_db(self):
        self.db_read()
        self._update_local_roots_path()
        self._save_to_local_registry()

    def _local_registry_key(self):
        return str(self.cnx.path) + "|" + self.name

    def _save_to_local_registry(self):
        """
        keep the project settings on the user computer, to open the project offline
        """
        path = get_local_registry_path()
        registry = fu.read_data(path) if os.path.exists(path) else {}
        registry[self._local_registry_key()] = dict(self._storage_vars)
        fu.write_data(path, registry)

    def init_from_local_registry(self):
        """
        read the project settings saved by a previous online session
        """
        path = get_local_registry_path()
        registry = fu.read_data(path) if os.path.exists(path) else {}
        if self._local_registry_key() not in registry:
            raise PulseError("project " + self.name + " has never been opened online on this computer")
        self._storage_vars.update(registry[self._local_registry_key()])
        self._update_local_roots_path()

    def initialize_sandbox(self):
        # create local data directories
        for directory in [self.work_data_directory,
                          self.commit_product_data_directory,
                          self.work_product_data_directory]:
            if not os.path.isdir(directory):
                os.makedirs(directory)
            # if platform is windows, hide the directory with ctypes
            if sys.platform == "win32":
                ctypes.windll.kernel32.SetFileAttributesW(os.path.dirname(directory), 2)

        # write connexion path and settings to local project settings
        json_path = os.path.join(self.work_directory, cfg.pulse_data_dir, cfg.project_settings)
        data = {'connection': self.cnx.get_settings()}
        with open(json_path, "w") as write_file:
            json.dump(data, write_file, indent=4, sort_keys=True)

    def get_resource(self, uri):
        """
        return a project resource based on its entity name and its type
        will return None on a missing resource

        :param uri: the resource uri
        :return: a pulse Resource
        """
        uri_dict = uri_standards.convert_to_dict(uri)
        try:
            resource = Resource(self, uri_dict["entity"], uri_dict["resource_type"]).db_read()
        except PulseDatabaseMissingObject:
            return
        except PulseOfflineError:
            # offline : the resource data is unknown, but local work areas and products can still be used
            return Resource(self, uri_dict["entity"], uri_dict["resource_type"])
        return resource

    def create_template(self, resource_type, repository=None, source_resource=None):
        uri = uri_standards.convert_from_dict({"entity": cfg.template_name, "resource_type": resource_type})
        return self.create_resource(uri, repository,  source_resource)

    def create_resource(self, uri, repository=None, source_resource=None, publish_template=True):
        """
        create a new project's resource

        :param uri: uri of this new resource
        :param repository: a pulse Repository, if None, the project default repository is used
        :param source_resource: if given the resource content will be initialized with the given resource
        :param publish_template: create the version 0 from the resource template (default), see
            Resource.publish_from_template
        :return: the created resource object
        """

        dict_uri = uri_standards.convert_to_dict(uri)
        resource = Resource(self, dict_uri["entity"], dict_uri["resource_type"])

        if not repository:
            repository = self.default_repository

        # if a source resource is given keep its uri to db
        template_uri = None
        if source_resource:
            try:
                source_resource.get_commit("last")
            except PulseDatabaseMissingObject:
                raise PulseError("no commit found for template : " + source_resource.uri)

            template_uri = source_resource.uri

        resource.create(repository, template_uri)
        if publish_template:
            resource.publish_from_template()

        return resource

    def resolve_local_product_conflict(self, uri, strategy="error"):
        """
            return True if product has to be downloaded, False if not, and raise an Error if needed by strategy
        """
        work_version = self.get_work_area(uri)

        if not work_version:
            return True
        else:
            if strategy == "mine":
                return False
            if strategy == "error":
                raise PulseWorkConflict("Conflict with local work version : " + uri)
            if strategy == "theirs":
                work_version.trash()
                return True


class Connection:
    """
        connection instance to a Pulse database
    """
    def __init__(self, adapter, path="", username="", password="", offline=False, **settings):
        """
        :param offline: work without the database and the repositories : only the local work areas and the
            products already in the local cache are available (ie: add an input from the cache). The projects
            must have been opened online once on this computer.
        """
        self.offline = offline
        self.path = path
        self._adapter = adapter
        self._settings = settings
        if offline:
            self.db = OfflineDatabase()
            self.user_name = self.db.get_user_name()
            self.repositories = {}
            return
        self.db = import_adapter("database", adapter).Database(path, username, password, settings)
        self.user_name = self.db.get_user_name()
        self.repositories = self.get_repositories()

    def get_settings(self):
        return {'path': self.path, 'settings': self._settings, 'adapter': self._adapter}

    def get_repositories(self):
        repositories = {}
        db_repositories = self.db.get_repositories()
        for name in db_repositories:
            db_repo = db_repositories[name]
            repositories[name] = import_adapter("repository", db_repo['adapter']).Repository(
                db_repo['login'],
                db_repo['password'],
                db_repo['settings'])
        return repositories

    def get_projects(self):
        return self.db.get_projects()

    def create_project(self,
                       project_name,
                       work_user_root,
                       default_repository,
                       product_user_root,
                       use_linked_output_directory=True,
                       use_linked_input_directories=True
                       ):
        """
        create a new project in the connexion database
        work user root and product user root have to be independent
        environment variables can be used to define path. It should follow this convention : my_path/${MY_ENV_VAR}/

        :param project_name:
        :param work_user_root: user work space path where the project directory will be created
        :param product_user_root: user product space path where the project directory will be created
        :param default_repository: repository name use by default when a resource is created
        :param use_linked_output_directory: create a linked directory in each work directory to the current output
         product
        :param use_linked_input_directories: create a input directory in each work directory containing
         linked directories pointing to the input products
        :return: the new pulse Project
        """
        work_user_root = work_user_root.replace("\\", "/")
        product_user_root = product_user_root.replace("\\", "/")
        if work_user_root in product_user_root or product_user_root in work_user_root:
            raise PulseError("work user root and product user root should be independent")

        project = Project(self, project_name)
        self.db.create_project(project_name)
        project.create(
            default_repository,
            work_user_root,
            product_user_root,
            use_linked_output_directory,
            use_linked_input_directories
        )
        project._save_to_local_registry()
        return project

    def get_project(self, project_name):
        """
        return a pulse project from the database

        :param project_name: the pulse project's name
        :return: Project
        """
        project = Project(self, project_name)
        if self.offline:
            project.init_from_local_registry()
            return project
        try:
            project.init_from_db()
        except PulseDatabaseMissingObject:
            raise PulseError("Missing Project : " + project_name)
        return project

    def delete_project(self, project_name):
        self.db.delete_project(project_name)

    def add_repository(self, name, adapter, login="", password="", **settings):
        """
        add a new repository to the project.

        :param name: the new repository name
        :param adapter: must be an existing module from repository adapters.
        :param settings: dict containing the connection parameters passed to the module
        :param login: the repository login
        :param password: the repository password
        """
        if name in self.repositories:
            raise PulseError("Repository already exists : " + name)
        # test valid settings
        repository = import_adapter("repository", adapter).Repository(settings=settings, login=login, password=password)
        repository.test_settings()
        # write repo settings to db config
        self.repositories[name] = repository
        self.db.create_repository(name, adapter, login, password, settings)

    def edit_repository(self, name, adapter, login="", password="", **settings):
        """
        edit the repository property
        raise a PulseError if the repository is not found
        """
        if name not in self.repositories:
            raise PulseError("Repository does not exists : " + name)
        self.db.update(
            "_Config",
            "Repository",
            name,
            {"adapter": adapter, "settings": settings, "login": login, "password": password}
        )


def get_adapter_directories(adapter_type: str) -> List[Path]:
    """Get all adapter directories.

    By default, native Pulse's adapters directory is included.

    The user can declare a list of directories using the PULSE_ADAPTERS env var.
    The folders structure must be respected for every dir:
    ```
    {PULSE_ADAPTERS}/
    |--database_adapters
    |--repository_adapters
    ```

    Args:
        adapter_type (str): Adapter type (databases or repository)

    Returns:
        List[Path]: List of all path directories for the adapter type
    """
    adapter_directory_name = f"{adapter_type}_adapters"
    pulse_adapters_path = Path(Path(__file__).parent, adapter_directory_name)
    user_directories = [Path(path, adapter_directory_name) for path in os.environ.get("PULSE_ADAPTERS", "").split(",")]
    return [pulse_adapters_path] + [path for path in user_directories if path.exists()]


def get_adapter_list(adapter_type: str) -> FrozenSet[str]:
    """Get list of existing adapters' names.

    Args:
        adapter_type (str): Adapter type to get names of

    Returns:
        FrozenSet[str]: FrozenSet of adapters names
    """
    files = set()
    for directory in get_adapter_directories(adapter_type):
        files.update((filepath.stem for filepath in directory.glob("*.py")))

    return frozenset(files)


def import_adapter(adapter_type, adapter_name):
    """
    dynamically import a module adapter from plugins directory

    :param adapter_type: should be "database" or "repository"
    :param adapter_name:
    :return: the adapter module
    """
    adapters_directories = get_adapter_directories(adapter_type)
    
    # Try to find adapter name in all directories
    for adapter_dir_path in adapters_directories:
        path = adapter_dir_path.joinpath(f"{adapter_name}.py")
        if path.is_file():  # Load module
            spec = importlib.util.spec_from_file_location(adapter_type, path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

            return mod

    # Failed to find adapter, raise error
    raise ModuleNotFoundError(
        f"{adapter_name} not found in none of these locations"
        ":\n{chr(10).join([path.as_posix() for path in adapters_directories])}")


def get_project_from_path(path, username="", password=""):
    path = os.path.normpath(path)
    path_list = path.split(os.sep)
    mode = None

    # find the pulse_data_dir to determine if it's a product or work URI
    for i in range(1, len(path_list)):
        if os.path.exists(os.path.join(path, cfg.pulse_data_dir, "works")):
            mode = "work"
            break
        path = os.path.dirname(path)
    if not mode:
        raise PulseError("can't convert path to uri, no project found")
    project_name = path.split(os.sep)[-1]
    project_settings = fu.read_data(os.path.join(path, cfg.pulse_data_dir, cfg.project_settings))
    cnx = Connection(
        adapter=project_settings['connection']['adapter'],
        path=project_settings['connection']['path'],
        username=username,
        password=password,
        **project_settings['connection']['settings']
    )
    return cnx.get_project(project_name)
