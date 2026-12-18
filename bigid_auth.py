# Compatibility shim: the implementation lives in v2_api/bigid_auth.py.
import sys

import v2_api.bigid_auth as _impl

sys.modules[__name__] = _impl
