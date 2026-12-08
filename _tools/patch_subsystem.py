# -*- coding: utf-8 -*-
"""稳健版：改 exe 子系统时遇到占用（WinError 5）自动重试。"""
import os
import sys
import time

import pefile


def main(path):
    for attempt in range(6):
        try:
            pe = pefile.PE(path)
            cur = pe.OPTIONAL_HEADER.Subsystem
            if cur == 2:
                pe.close()
                print("已是无控制台程序：%d" % cur)
                return 0
            pe.OPTIONAL_HEADER.Subsystem = 2
            data = pe.write()
            pe.close()
            tmp = path + ".new"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
            check = pefile.PE(path)
            ok = check.OPTIONAL_HEADER.Subsystem == 2
            check.close()
            print("子系统 %d -> %d  %s  %d 字节"
                  % (cur, 2 if ok else -1, "成功" if ok else "失败",
                     os.path.getsize(path)))
            return 0 if ok else 1
        except Exception as exc:
            print("第 %d 次失败：%r" % (attempt + 1, exc))
            time.sleep(1.5)
            try:
                if os.path.exists(path + ".new"):
                    os.remove(path + ".new")
            except Exception:
                pass
    return 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法：python patch_subsystem.py <exe路径>")
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
