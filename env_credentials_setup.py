# Compatibility shim: the implementation lives in v2_api/env_credentials_setup.py.
import sys

import v2_api.env_credentials_setup as _impl

sys.modules[__name__] = _impl
