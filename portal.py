#!/usr/bin/env python3
"""Deprecated Portal import/CLI compatibility alias. Use remotepaw instead."""
import sys
import remotepaw as _impl

if __name__ == "__main__":
    _impl.cli()
else:
    # Share globals, including monkeypatches, rather than copying attributes.
    sys.modules[__name__] = _impl
