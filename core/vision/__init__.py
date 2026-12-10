"""Plate detection and OCR."""
import threading as _threading

# The detector / OCR models are loaded once per process and shared. Web requests run on several
# threads, and the models are not documented as thread-safe, so one inference runs at a time.
INFERENCE_LOCK = _threading.RLock()
