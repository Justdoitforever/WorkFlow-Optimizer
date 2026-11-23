"""Equity Research Workbench core package (no UI code here)."""

import os

# numpy's OpenBLAS reserves a work buffer per CPU thread the moment numpy is imported (plotly and PIL
# import it): about 360 MB of committed memory on a 12-thread laptop, for linear algebra this app never
# does. One thread keeps it to about 20 MB. Set before anything imports numpy; a value already in the
# environment wins. FinBERT's own threads are separate (torch; see erw.nlp.finbert._limit_threads).
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

__version__ = "0.1.0"
