"""py2rs: translate a typed subset of Python into Rust, exactly or not at all."""

from .errors import Unsupported
from .translator import translate

__all__ = ["translate", "Unsupported"]
__version__ = "0.1.0"
