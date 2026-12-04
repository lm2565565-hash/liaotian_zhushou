"""PyInstaller 入口：以包的方式导入 app，避免冻结后相对导入失效。"""

import sys

from app.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
