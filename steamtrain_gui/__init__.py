"""Desktop interface for steamtrain (GPL-3.0-or-later).

Ships in the same package as the Core, but stays a separate program: the Core
is MIT and dependency-free, and this half links PyQt6 and therefore carries
the GPL. It runs the Core as a command and never imports it; see LICENSING.md.
"""

__version__ = "0.8.0"
