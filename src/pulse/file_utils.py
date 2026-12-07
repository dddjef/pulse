import os
import json
import hashlib
import shutil
import sys
import subprocess
from stat import S_IREAD, S_IRGRP, S_IROTH, S_IWUSR


def md5(filepath):
    hash_md5 = hashlib.md5()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()


def compare_directory_content(current_work_data, past_work_data):
    file_changes = {}
    for filepath in current_work_data:
        if filepath.endswith(".pipe"):
            continue
        if filepath in past_work_data:
            if current_work_data[filepath]['checksum'] != past_work_data[filepath]['checksum']:
                file_changes[filepath] = "edited"
            past_work_data.pop(filepath)
        else:
            file_changes[filepath] = "added"

    for filepath in past_work_data:
        if not filepath.endswith(".pipe"):
            file_changes[filepath] = "removed"
    return file_changes


def get_directory_content(directory, ignore_list=None):
    files_dict = {}
    if ignore_list:
        ignore_list = [p.replace(os.sep, '/') for p in ignore_list]
    else:
        ignore_list = []
    for root, dirs, files in walk(directory):
        dirs[:] = [d for d in dirs if os.path.join(root, d).replace(os.sep, '/') not in ignore_list]
        for f in files:
            filepath = os.path.join(root, f)
            relative_path = filepath[len(directory):]
            files_dict[relative_path] = {"checksum": md5(filepath)}
    return files_dict


def test_path_write_access(path):
    try:
        os.rename(path, path + 'tmp')
        os.rename(path + 'tmp', path)
    except:
        return False
    return True


def read_data(filepath):
    with open(filepath, "r") as read_file:
        return json.load(read_file)


def write_data(filepath, data):
    if os.path.exists(filepath):
        os.remove(filepath)
    directory = os.path.dirname(filepath)
    if not os.path.isdir(directory):
        os.makedirs(directory)
    with open(filepath, "w") as write_file:
        json.dump(data, write_file, indent=4, sort_keys=True)


def json_list_remove(json_path, item):
    json_list = read_data(json_path)
    json_list.remove(item)
    write_data(json_path, json_list)


def json_list_append(json_path, item):
    if not os.path.exists(json_path):
        json_list = []
    else:
        json_list = read_data(json_path)
    if item not in json_list:
        json_list.append(item)
        write_data(json_path, json_list)


def json_list_init(json_path):
    write_data(json_path, [])


def json_filename_to_uri(filename):
    return os.path.basename(filename).replace(".json", "")


def uri_to_json_filename(uri):
    return uri + ".json"


def json_list_get(json_path):
    if not os.path.exists(json_path):
        return []
    else:
        return read_data(json_path)


def remove_empty_parents_directory(directory, root_dirs=[]):
    if not os.path.exists(directory):
        return
    while not os.listdir(directory):
        os.rmdir(directory)
        directory = os.path.dirname(directory)
        if directory.endswith(":") or directory in root_dirs:
            break


def copytree(src, dst, ignore=None):
    """
    based on shutil.copytree but using the copyfile function to avoid permission error on linux
    could be removed on python 3 since there's the copy_function argument with shutil.copytree
    """
    names = os.listdir(src)
    if ignore is not None:
        ignored_names = ignore(src, names)
    else:
        ignored_names = set()

    if not os.path.exists(dst):
        os.makedirs(dst)

    for name in names:
        if name in ignored_names:
            continue
        srcname = os.path.join(src, name)
        dstname = os.path.join(dst, name)

        if os.path.isdir(srcname):
            copytree(srcname, dstname, ignore)
        else:
            if not os.path.exists(dstname):
                shutil.copyfile(srcname, dstname)


def move_file(src_path, dst_path):
    dst_path = dst_path.replace("\\", "/")
    new_dir = os.path.split(dst_path)[0]
    if not os.path.isdir(new_dir):
        os.makedirs(new_dir)
    shutil.move(src_path, dst_path)


def make_directory_link(source, destination):
    # remove old source directory if needed
    if os.path.exists(source):
        os.remove(source)
    # if system is windows make a junction (symlink requires admin privileges)
    if sys.platform == "win32":
        cmd = ('mklink /j "' + source + '" "' + destination + '"')
        with open(os.devnull, 'wb') as none_file:
            subprocess.call(cmd.replace("\\", "/"), shell=True, stdout=none_file, stderr=none_file)
    else:
        os.symlink(destination, source)


def lock_directory_content(directory, lock=True):
    for root, directories, files in walk(directory):
        for f in files:
            if lock:
                os.chmod(os.path.join(root, f), S_IREAD | S_IRGRP | S_IROTH)
            else:
                os.chmod(os.path.join(root, f), S_IWUSR | S_IREAD)


def get_file_list(root_directory, excluded_patterns=[]):
    files_dict = {}
    for root, dirs, files in walk(root_directory):
        dirs[:] = [d for d in dirs if d not in excluded_patterns]
        for f in files:
            filepath = os.path.join(root, f)
            relative_path = filepath[len(root_directory):]
            files_dict[relative_path.replace(os.sep, "/")] = {"checksum": md5(filepath)}
    return files_dict


def path_join(a, *args):
    path = os.path.join(a, *args)
    return path.replace("\\", "/")


def get_directory_list(root_directory, excluded_patterns=[]):
    directory_list = []
    for root, dirs, files in walk(root_directory):
        dirs[:] = [d for d in dirs if d not in excluded_patterns]
        for d in dirs:
            dir_path = os.path.join(root, d)
            relative_path = dir_path[len(root_directory):]
            directory_list.append(relative_path.replace(os.sep, "/"))

    return directory_list


def remove_directory_link(path):
    """
    remove a directory link (symlink or windows junction) without touching its target.
    Raise an OSError if the path is a real directory.
    """
    if not os.path.lexists(path):
        return
    is_junction = getattr(os.path, "isjunction", lambda p: False)(path)
    if os.path.islink(path) or is_junction or sys.platform == "win32":
        # on windows without os.path.isjunction (python < 3.12), os.remove fails on a real directory
        os.remove(path)
    else:
        raise OSError("not a directory link : " + path)


def is_directory_link(path):
    """
    return True if the path is a directory link : a symlink, or a windows junction.
    On windows before python 3.12, os.walk doesn't detect junctions and walks through them.
    """
    if os.path.islink(path):
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if is_junction:
        return is_junction(path)
    if sys.platform == "win32":
        try:
            os.readlink(path)
            return True
        except (OSError, ValueError):
            return False
    return False


def walk(directory):
    """
    os.walk, top down, without walking through directory links (symlinks, windows junctions) :
    a product inputs link must never be listed, locked or unlocked as part of the product
    """
    for root, dirs, files in os.walk(directory, topdown=True):
        dirs[:] = [d for d in dirs if not is_directory_link(os.path.join(root, d))]
        yield root, dirs, files


def replace_tokens(name, values):
    """
    replace the naming tokens in a name or a path : {"__entity__": "anna"} turns __entity___rig.blend into anna_rig.blend
    """
    for token, value in values.items():
        name = name.replace(token, value)
    return name


def apply_naming_tokens(directory, values):
    """
    rename the files and directories of a directory containing naming tokens, deepest first
    """
    paths = []
    for root, dirs, files in walk(directory):
        paths += [os.path.join(root, name) for name in dirs + files]
    for path in sorted(paths, key=lambda p: p.count(os.sep), reverse=True):
        name = os.path.basename(path)
        new_name = replace_tokens(name, values)
        if new_name != name:
            os.rename(path, os.path.join(os.path.dirname(path), new_name))
