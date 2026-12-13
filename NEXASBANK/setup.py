import os
import sys

from setuptools import Extension, setup

extra_link_args = []
if sys.platform == "win32" and os.environ.get("NEXASBANK_USE_MINGW") == "1":
    extra_link_args = [
        "-static",
        "-static-libgcc",
        "-static-libstdc++",
        "-Wl,-Bstatic",
        "-lwinpthread",
        "-Wl,-Bdynamic",
    ]


setup(
    name="nexasbank-ledger",
    version="1.0.0",
    ext_modules=[
        Extension(
            "ledger",
            sources=["ledger.cpp"],
            language="c++",
            extra_link_args=extra_link_args,
        )
    ],
)
