"""Register a VM that was started in the Colab web UI with the official CLI.

Not imported by this package. bridge.py runs it with the Python interpreter that
the `colab` command itself uses, because the CLI has no public command for this.
It relies on CLI internals. Written against google-colab-cli 0.8.1.
"""
import sys

try:
    from colab_cli.common import state
    from colab_cli.state import SessionState
except ImportError as error:
    sys.exit(f"This google-colab-cli version is not compatible with adoption: {error}")

name, endpoint = sys.argv[1:]
if state.store.get(name):
    sys.exit(f"A session named {name} already exists.")
if any(s.endpoint == endpoint for s in state.store.list().values()):
    sys.exit(f"{endpoint} is already registered under another session name.")
vm = next((a for a in state.client.list_assignments() if a.endpoint == endpoint), None)
if vm is None:
    sys.exit(f"{endpoint} is not among the running VMs.")
proxy = vm.runtime_proxy_info
state.store.add(SessionState(
    name=name, endpoint=endpoint, token=proxy.token, url=proxy.url, token_expires_at=proxy.expires_at(),
    variant=vm.variant.name, accelerator=vm.accelerator.value, machine_shape=vm.machine_shape.name,
))
print("adopted")
