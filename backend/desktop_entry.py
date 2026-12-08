"""PyInstallerが使う入口。ユーザー向けの端末操作は不要。"""
from desktop.launcher import main

if __name__ == "__main__":
    raise SystemExit(main())
