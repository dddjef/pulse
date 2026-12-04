DEFAULT_VERSION_PADDING = 3
DEFAULT_VERSION_PREFIX = "V"
template_name = "_template"
pulse_filename = ".pulse"
pulse_data_dir = ".pulse_data"
project_settings = "project_settings.json"
work_output_dir = "output"
work_input_dir = "inputs"
input_data_filename = "input_data.json"
# work file declaring the inputs of each representation, versioned with the work
product_inputs_filename = "product_inputs.json"
# a version product directory only contains representation directories
default_representation = "main"
# the work is the "work" representation of a version : the one checked out by default.
# It's stored apart in the repository, and can be used as an input like any representation.
work_representation = "work"
# names reserved for inputs directories and for representations directories in products
reserved_names = (work_input_dir, work_representation)
