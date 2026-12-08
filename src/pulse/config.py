DEFAULT_VERSION_PADDING = 3
DEFAULT_VERSION_PREFIX = "V"
template_name = "_template"
pulse_filename = ".pulse"
pulse_data_dir = ".pulse_data"
project_settings = "project_settings.json"
# names starting with reserved_prefix belong to Pulse : work area directories, product names, product inputs
# directory. A user can't create a product or a work area directory with such a name.
reserved_prefix = "_"
work_output_dir = "_output"
work_input_dir = "_inputs"
input_data_filename = "input_data.json"
# work file declaring the inputs of each product, versioned with the work
product_inputs_filename = "product_inputs.json"
# a version products directory only contains product directories
default_product = "main"
# the work is the "_work" product of a version : the one checked out by default.
# It's stored apart in the repository, and can be used as an input like any product.
work_product = "_work"
# tokens replaced in the files and directories names of a template, at the first checkout of a resource :
# __entity___rig.blend becomes anna_rig.blend for anna-rig
naming_tokens = {"__entity__": "entity", "__type__": "resource_type"}
