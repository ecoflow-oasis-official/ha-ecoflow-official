"""Exercise real imports and API binding against the manifest-managed library."""

import importlib
from importlib.metadata import version
import json
from pathlib import Path
import subprocess
import struct
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock

from packaging.requirements import Requirement


COMPONENT = Path(__file__).resolve().parents[1] / "custom_components/ha_ecoflow_official"


class PymodbusDependencyTests(unittest.TestCase):
    def test_import_order_is_safe_with_shared_and_fallback_links(self):
        # Import real integration modules without executing HA-only __init__.py.
        # Each fresh interpreter tests an independent process-wide import order.
        script = r'''
import importlib
from importlib.metadata import version
import json
from pathlib import Path
import sys
from types import ModuleType
from packaging.requirements import Requirement

component = Path(sys.argv[1])
core_first, shared = sys.argv[2] == "True", sys.argv[3] == "True"
before_path = list(sys.path)
if core_first:
    import pymodbus
    from pymodbus.client import ModbusTcpClient
    original_client = ModbusTcpClient
if shared:
    for name in ("homeassistant", "homeassistant.components",
                 "homeassistant.components.modbus", "modbus_connection"):
        module = ModuleType(name)
        module.__path__ = []
        sys.modules[name] = module
    shared_module = sys.modules["homeassistant.components.modbus"]
    shared_module.async_get_unit = lambda *args: None
    shared_module.async_get_temporary_unit = lambda *args: None
    connection = sys.modules["modbus_connection"]
    connection.ModbusExceptionError = RuntimeError
    connection.ModbusTcpParams = dict
package = ModuleType("_ecoflow_dependency_test")
package.__path__ = [str(component)]
sys.modules[package.__name__] = package
client = importlib.import_module(package.__name__ + ".modbus_client")
link = importlib.import_module(package.__name__ + ".link")
import pymodbus
from pymodbus.client import ModbusTcpClient
requirements = json.loads((component / "manifest.json").read_text())["requirements"]
requirement = next(Requirement(value) for value in requirements
                   if Requirement(value).name == "pymodbus")
assert version("pymodbus") in requirement.specifier
assert pymodbus.__version__ == version("pymodbus")
assert client.ModbusTcpClient is ModbusTcpClient
if core_first:
    assert original_client is ModbusTcpClient
assert link.HAS_SHARED_CONNECTION is shared
assert sys.path == before_path
assert not (component / "vendor").exists()
for name, module in list(sys.modules.items()):
    if name == "pymodbus" or name.startswith("pymodbus."):
        assert not Path(module.__file__).is_relative_to(component)
'''
        for core_first in (False, True):
            for shared in (False, True):
                with self.subTest(core_first=core_first, shared=shared):
                    result = subprocess.run(
                        [sys.executable, "-I", "-c", script, str(COMPONENT),
                         str(core_first), str(shared)],
                        capture_output=True, text=True, timeout=20,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_real_client_binds_read_and_both_write_apis(self):
        package = ModuleType("_ecoflow_client_api_test")
        package.__path__ = [str(COMPONENT)]
        sys.modules[package.__name__] = package

        def unload_test_package():
            for name in list(sys.modules):
                if name == package.__name__ or name.startswith(package.__name__ + "."):
                    sys.modules.pop(name, None)

        self.addCleanup(unload_test_package)
        module = importlib.import_module(package.__name__ + ".modbus_client")
        client = module.ModbusClient({"host": "192.0.2.1", "unit_id": 7})
        self.addCleanup(client.close)
        client._ensure_connected = Mock()
        # Intercept after the real library has bound its keyword-only API and
        # constructed wire PDUs, so permissive read/write mocks cannot hide errors.
        requests = []

        def execute(no_response_expected, request):
            self.assertFalse(no_response_expected)
            requests.append(request)
            return SimpleNamespace(isError=lambda: False, registers=[0x1234, 0x5678])

        def encode_request(request):
            # 3.16 renamed this library hook; neither is called by our client.
            encoder = getattr(request, "x_encode", None) or request.encode
            return encoder()

        client._client.execute = execute
        self.assertEqual(client.read_one({"offset": 0x1004, "dtype": "UINT32"}), 0x12345678)
        client.write_value(0x025F, "UINT16", 1)
        client.write_value(0x1600, "UINT32", 0x12345678)
        self.assertEqual([request.function_code for request in requests], [3, 6, 16])
        self.assertEqual([getattr(request, "dev_id", getattr(request, "slave_id", None))
                          for request in requests], [7, 7, 7])
        self.assertEqual([request.address for request in requests],
                         [40001 + 0x1004, 40001 + 0x025F, 40001 + 0x1600])
        self.assertEqual(requests[0].count, 2)
        self.assertEqual(encode_request(requests[1]), struct.pack(">HH", 40001 + 0x025F, 1))
        self.assertEqual(encode_request(requests[2]),
                         struct.pack(">HHBHH", 40001 + 0x1600, 2, 4, 0x1234, 0x5678))

    def test_installed_version_matches_manifest(self):
        requirements = json.loads((COMPONENT / "manifest.json").read_text())["requirements"]
        requirement = next(Requirement(value) for value in requirements
                           if Requirement(value).name == "pymodbus")
        self.assertIn(version("pymodbus"), requirement.specifier)
