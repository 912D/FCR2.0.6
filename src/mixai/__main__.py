"""``python -m mixai``：等价于 ``python -m mixai.app``。"""
from __future__ import annotations

import sys

from mixai.app import main

if __name__ == "__main__":
    sys.exit(main())
