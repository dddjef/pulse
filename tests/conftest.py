import os
import sys
import tempfile

# tests import their helpers as top level modules (import utils, import test...)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# write test data in a temporary directory, unless the user asked for a specific one
if not os.environ.get("PULSE_TEST_DATA"):
    os.environ["PULSE_TEST_DATA"] = os.path.join(tempfile.mkdtemp(prefix="pulse_tests_"), "out")

# the offline projects registry of the tests stays in a temporary directory
if not os.environ.get("PULSE_USER_DATA"):
    os.environ["PULSE_USER_DATA"] = tempfile.mkdtemp(prefix="pulse_user_data_")
