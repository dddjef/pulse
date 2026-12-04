import os
from pulse.exception import *
import pulse.config as cfg
import re
from pathlib import Path


def is_valid(uri):
    if re.match(r'[A-Za-z0-9._]+-[A-Za-z0-9._]+@*[A-Za-z0-9._]*', uri):
        return True
    return False


def is_mutable(uri):
    uri_dict = convert_to_dict(uri)
    if not uri_dict["version"]:
        return True
    return uri_dict["version"].isalpha()


def convert_to_dict(uri_string):
    """
    transform a string uri in a dict uri

    :param uri_string:
    :return uri dict:
    """
    if not is_valid(uri_string):
        raise PulseUriError("Uri not valid : " + uri_string)

    subpath_split = uri_string.split("/", 1)
    uri_split = subpath_split[0].split("@")
    resource_split = uri_split[0].split("-")
    entity = resource_split[0]
    resource_type = resource_split[1]

    if len(uri_split) > 1:
        version = uri_split[1]
    else:
        version = None

    if len(subpath_split) > 1:
        subpath = subpath_split[1]
    else:
        subpath = ""

    return {
        "entity": entity,
        "resource_type": resource_type,
        "version": version,
        "subpath": subpath
    }


def convert_from_dict(uri_dict):
    """
    transform a dictionary to an uri.

    :param uri_dict: dictionary with minimum keys "entity" and "resource_type", optionally "product type" and "version"
    :return: uri string
    """
    uri = uri_dict["entity"] + "-" + uri_dict['resource_type']
    if 'version' in uri_dict and uri_dict['version']:
        uri += "@" + str(uri_dict['version'])
    if 'subpath' in uri_dict and uri_dict['subpath']:
        if uri_dict['subpath'].startswith("/"):
            uri_dict['subpath'] = uri_dict['subpath'][1:]
        subpath = uri_dict['subpath']
        if subpath != "":
            uri += "/" + subpath
    return uri


def path_to_uri(path):
    path = os.path.normpath(os.path.abspath(path))
    mode = None
    uri_dict = {}

    # find the pulse_data_dir to determine pulse root and if it's a product or work context.
    # Walk from the filesystem root down, so the closest root to the drive wins (same as before).
    pulse_root = ""
    for candidate in reversed([Path(path)] + list(Path(path).parents)):
        if os.path.exists(os.path.join(candidate, cfg.pulse_data_dir, "works")):
            mode = "work"
        elif os.path.exists(os.path.join(candidate, cfg.pulse_data_dir, "work_products")):
            mode = "product"
        if mode:
            pulse_root = str(candidate)
            break
    if not mode:
        raise PulseError("can't convert path to uri, no pulse root found : " + path)

    # convert pulse path to URI dict
    pulse_path_split = os.path.relpath(path, pulse_root).split(os.sep)
    try:
        split_dir = pulse_path_split[0].split("-")
        uri_dict['entity'] = split_dir[0]
        uri_dict['resource_type'] = split_dir[1]
        if mode == "product":
            uri_dict['version'] = int(pulse_path_split[1].replace(cfg.DEFAULT_VERSION_PREFIX, ""))
            if len(pulse_path_split) > 2:
                subpath = ""
                for item in pulse_path_split[2:]:
                    subpath += "/" + item
                uri_dict['subpath'] = subpath
    except ValueError:
        raise PulseError("can't convert path to uri, malformed path")

    return convert_from_dict(uri_dict)


def edit(uri_string, edit_dict):
    uri_dict = convert_to_dict(uri_string)
    for k, v in edit_dict.items():
        uri_dict[k] = v
    return convert_from_dict(uri_dict)


def uri_to_filename(uri):
    return uri.replace("/", "~")


def filename_to_uri(filename):
    return filename.replace("~", "/")


def get_representation(uri):
    """
    return the representation targeted by a product uri. The uri subpath is the representation name,
    the default representation is used if the uri has no subpath.

    :param uri: product uri, ie : anna-rig@3/ld
    :return: representation name
    """
    subpath = convert_to_dict(uri)["subpath"].strip("/")
    if not subpath:
        return cfg.default_representation
    if subpath != cfg.work_representation:
        check_representation_name(subpath)
    return subpath


def get_explicit_representation(uri):
    """
    return the representation written in the uri, None if the uri has no subpath
    """
    if not convert_to_dict(uri)["subpath"].strip("/"):
        return None
    return get_representation(uri)


def get_resource_uri(uri):
    """
    return the resource part of an uri, ie : anna-rig@3/ld -> anna-rig
    """
    uri_dict = convert_to_dict(uri)
    return convert_from_dict({"entity": uri_dict["entity"], "resource_type": uri_dict["resource_type"]})


def check_representation_name(name):
    """
    raise a PulseUriError if the name can't be used as a representation (or input) name
    """
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise PulseUriError("invalid name : " + str(name))
    if name in cfg.reserved_names:
        raise PulseUriError("reserved name : " + name + " (" + ", ".join(cfg.reserved_names) + ")")


def default_input_name(uri):
    """
    return the default input name for a product uri : the uri without its version, and without the
    representation when it's the default one. The version is never part of the name, so the paths written
    in files through the inputs directory stay valid when the input is updated.
    The input directory name is uri_to_filename(input name).

    :param uri: product uri, ie : anna-rig@3/ld
    :return: input name, ie : anna-rig/ld
    """
    uri_dict = convert_to_dict(uri)
    name = convert_from_dict({"entity": uri_dict["entity"], "resource_type": uri_dict["resource_type"]})
    representation = get_representation(uri)
    if representation != cfg.default_representation:
        name += "/" + representation
    return name


def check_input_name(name):
    """
    raise a PulseUriError if the name can't be used as an input name (a "/" is allowed, see uri_to_filename)
    """
    if not name or "\\" in name or name == cfg.work_input_dir or ".." in name.split("/"):
        raise PulseUriError("invalid input name : " + str(name))
