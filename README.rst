Pulse
=====

Pulse is a version control system designed for creative projects.
It allows artists to work locally, even from home, and ensure a coherence in path and versionning.

Why would you need Pulse?

- to work a project at multiple locations, with the exact same path to access files for everyone
- to optimize the network charge, even remote artists with low bandwidth can be involved
- to guarantee your data integrity, by freezing and versionning every published file
- to split the data between storage according to your needs and transparently for the artist

How does this python library look like?

>>> # connect to a pulse database and get a project from it
prj = pulse.Connection("mysql", "127.0.0.1", login="John", password="Snow").get_project("GOT")

>>> # create a new resource in this project, animation of shot 99
shot_anim = prj.create_resource("shot99-animation")

>>> # check out this resource in the user work space
shot_anim_work = shot_anim.checkout()

>>> # add the last Joe's proxy rig to this shot (download it to user space if needed)
shot_anim_work.add_input("joe-rig.proxy")

>>> # publish the new resource version and its related products
shot_anim_work.publish()

Pulse is just a library, it's up to you to automatize and configure it to your needs.
You will find a example CLI and a GUI provided with this project. The GUI needs PyQt5
(``pip install -e .[gui]``) and starts with ``python gui/pulse_gui.py`` : the Project view lists the resources,
their versions and the products of each version, the Sandbox view lists the work areas being worked, with
their products and inputs.
Pulse library is written in pure python, requires Python 3.11+, and is tested on Windows, Linux and macOS.

Run the tests with ``pip install -e . pytest`` then ``pytest`` (the GUI tests are skipped without PyQt5). MySQL and FTP adapter tests need a
``tests/custom_adapters_config.ini`` file and are skipped otherwise.

Version Control System
======================
You can think of Pulse as a version control system. Like SVN, the user checkout the resource to get a working copy,
and publish to publish a new version. Pulse shares a few concepts with other VCS:

- Pulse manages the versionning, the user doesn't think about it, he just commits
- a committed resource is stored in a repository, it won't be modified anymore, never. You can rely on your data.
- there's a diff system, showing you the change you made since last version.
- there's a lock system, preventing concurrent work

Anyway, there's a big difference with other VCS : Pulse doesn't deal with files, it deals with resources. You can see resource as
a files container, those files will be checkout together, worked together, publish and versioned together.
A character surfacing is a resource, a shot layout is a resource, etc...
The resource is the project's unit : a resource can't be split between repositories, and a resource is versioned as a whole.


But they are also a few differences which make Pulse so spicy...

Path consistency
=========================
The best way to ensure that artists respect the project path and naming convention is to do it for them.
Every files registered by Pulse must be located into a resource folder, and those folder are created and managed by Pulse.

Unlike other VCS, the user doesn't chose the resource path, it is built by Pulse based on the project configuration.
The user just check out the resource by its name, and the files will be downloaded at the very same path for everyone else working on the project.


Tracking Dependencies
=====================
Another difference from a classical version system, is the dependencies tracking. If a user needs to add an input to his working copy,
he has to declare it. All resources inputs and outputs versions are tracked by Pulse.
So when a user checkout a resource, all the needed inputs will be downloaded in the user cache, only if they're not already there. He can even check out all the resources during the night, to optimize his bandwidth.
Dependencies tracking also helps to purged unused resources. Pulse have utilities for this based on the unused time.


Resources, work areas, products and inputs
==========================================
An artist works a **resource** (``anna-rig``, ``sh010-lighting``) in a **work area** (``WorkArea``).
A published version of a resource is a set of **products** published together : always ``_work``, the work
area state, plus the products it generates (``main`` by default, ``ld``, ``hd``, ``abc``...). Each product
can have **inputs** : links to products of other resources. The work area inputs are the inputs of its
``_work`` product.

Products are created in the work area ``_output`` directory, one directory per product. ``add_product``
validates the name and returns the directory; creating the directory by hand works too. A file directly
in ``_output`` is refused at publish.

**Reserved names.** The names starting with ``_`` belong to Pulse : the work area ``_output`` and ``_inputs``
directories, the ``_work`` product and the ``_inputs`` directory of each product. A product name can't start
with ``_``; the input names (the entries inside ``_inputs``) can ::

    work.add_input("anna-tex/ld", input_name="tex_ld")
    path = work.add_product("ld", inputs=["tex_ld"])   # _output/ld/, with ld/_inputs/tex_ld
    # export the rig in path
    work.publish()

A product uri is ``resource@version/product`` : ``anna-rig@3/ld``. Without product, ``main`` is used.
Without version, the last version containing the product is used. An input links
``{work area}/_inputs/{input name}`` to the product root, and the default input name has no version
(``anna-rig/ld``, directory ``anna-rig~ld``), so the paths written in files stay valid when the input is
updated.

A product is a self-contained unit : its files and an ``_inputs`` directory with the same names as in the
work area (none by default, see ``set_product_inputs``). A file referencing ``_inputs/tex_ld/diffuse.png``
relatively to itself stays valid in the work area, once published, and for its consumers, as long as the
path stays inside the product (a file in a sub directory can use ``../_inputs/...``, the consumers always
link the product root) and the DCC exports it without remapping the paths (ie: Blender ``save_as_mainfile(copy=True, relative_remap=False)``).
The links are not stored in the repository : they are rebuilt from the database on download, and the
inputs are downloaded transitively. Pulse never reads the files content : the declaration is given by the
caller, typically a pipeline publisher which reads the paths with the DCC API.

The work product
================
The ``_work`` product is the one checked out by default, as an editable work area. A published work can be
an input like any product (``anna-rig@3/_work``) : it's downloaded read only in the local cache, with its
own inputs rebuilt transitively, so the paths written in its files stay valid. With
``consider_work_area=True``, the input can link a local unpublished work area instead.

A master and its shots : each shot work area takes the master work as input (``seq010-master/_work``), so
each shot version records in its work inputs the master version it comes from. A pipeline tool can update
the shots from its own sandbox (``Project.set_local_roots``), producing each shot products from the shot
work area.

Production rules
================
**Lock.** A checkout locks the resource for its user (``checkout(lock=False)`` to skip it), trashing the
work area releases the lock. Someone else can't check out or publish a locked resource.

**Products emptied.** A publish empties the work area products : the next version starts with the expected
products as empty directories (the products of the last template version), so every version is a fresh
export. A checkout does the same (``checkout(restore_products="last")`` restores the checked out version
products, ``"template"`` the template ones). ``publish(keep_products=True)`` keeps a copy of the products,
and ``work.restore_products(products=None, version="last")`` brings them back after a publish (ie: the artist
changes his mind). ``status()`` reports the products files added, edited or removed since the previous
version; the removed ones are not a change to publish on their own.

**Unchanged products.** A product identical to the previous version (same files and same frozen inputs) is
published as is : it's on purpose (ie: the ld product restored and not generated again for a minor change of
the hd one). ``version.unchanged_products`` lists them, and ``version.products_origin`` gives the version which
really produced each product : an unchanged product keeps the version it comes from.

**Templates and version 0.** The template of a resource is the template it was created from
(``create_resource(uri, source_resource=template)``), or the project template of its resource type
(``_template-{type}``, see ``create_template``). A source resource which is not a template only gives the
starting work files. Creating a resource publishes its **version 0** from the last template version
(``create_resource(uri, publish_template=False)`` to skip it) : its products can be used as inputs right away
(ie: a placeholder rig, so the animation can start in parallel), ``version.from_template`` gives the template
version, and a version 0 means nothing has been published yet. The first checkout starts from its work. In the
files and directories names, ``__entity__`` and ``__type__`` are replaced : ``__entity___rig.blend`` becomes
``anna_rig.blend`` for ``anna-rig``. ``resource.get_last_version()`` returns None when there's no version.

**Expected products and files.** The template defines what a publish must contain : the products of its
last version, and their files (named for the resource). Publishing a new template version changes them for
every resource using it, existing ones included. A publish fails if an expected product or file is missing,
or a product is empty, unless ``publish(allow_incomplete=True)``.

**Omitted versions.** ``version.set_omitted()`` hides a broken version from the "last" resolution, and
``set_omitted(False)`` restores it. The inputs which already use it keep it. New versions are numbered after
all versions, omitted ones included.

**Checksums.** A published version stores the checksum of each work file (``files``) and each product file
(``product_files``). Repository adapters can use them to avoid storing the same file twice.

**Dependencies both ways.** ``version.get_dependencies()`` lists what a version uses,
``version.get_consumers(product=None, recursive=False)`` lists the published versions using it. Recursively,
the next levels follow all the products of the consuming versions, since every product comes from its work.
To override a deep dependency (ie: the lighting uses the rig v1, built with textures v1, but wants the
textures v2), add the textures v2 as an input of the lighting.

**Offline.** ``Connection(adapter, path, offline=True)`` works without the database and the repositories :
work areas and products already in the local cache are available, ie: adding an input from the cache.
Without version, an input resolves to the last version in the local cache. Publishing and downloading raise
``PulseOfflineError``. A project must have been opened online once on the computer (its settings are kept in
``~/.pulse/projects.json``, or in the ``PULSE_USER_DATA`` directory).

Repositories
============
Each Pulse Resource is linked to a repository, and your project can contain many repositories, even from different type :
network share, ftp, google drive...
Pulse even comes with a plug-in adapter architecture which allow you
to write your very own repository type.


.. image:: multirepo.png
    :align: center

Documentation
=============
Pulse documentation is available on `readthedocs <https://pulsevs.readthedocs.io/en/latest/index.html>`_.

Q/A
===

My artists work all in the same location, what's the point to use Pulse?
    Pulse act like a local cache, it leverages greatly server access even in the same network. The fastest file transfer
    is the one which doesn't need to occur. Plus, it secures published files and prevent concurrent work.


What's the difference between Pulse and Shotgun?
    Pulse is not a production tracker, it does not care about what's approved or done.
    But it can be easily linked to shotgun with a specific database adapter, or with meta datas


