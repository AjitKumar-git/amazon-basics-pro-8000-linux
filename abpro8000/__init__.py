"""Companion software for the Amazon Basics Pro 8000 DPI Mouse on Linux.

Communicates safely over the Linux hidraw interface for the 1d57:fa60 (2.4 GHz
dongle) and 1d57:fa55 (wired USB-C) HID endpoints using strict read-modify-write
semantics, checksum verification, and conservative hardware guards.
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
