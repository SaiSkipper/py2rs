"""py2rs: translate a typed subset of Python into Rust, exactly or not at all."""

from .errors import Unsupported
from .clean import Translation, translate_clean
from .translator import translate

__all__ = ["translate", "translate_clean", "Translation", "Unsupported"]
__version__ = "0.2.0"
