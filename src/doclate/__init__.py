"""doclate: Layout-preserving PDF translation with 1:1 page alignment."""

from doclate.config import RunConfig
from doclate.pipeline import run_pipeline

__all__ = ["RunConfig", "__version__", "run_pipeline"]
__version__ = "0.1.0"
