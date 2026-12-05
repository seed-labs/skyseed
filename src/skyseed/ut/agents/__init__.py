"""Container-side agents for the M1 control protocol.

Imported in two contexts: as ``skyseed.ut.agents`` in tests, and flat on
``PYTHONPATH`` inside a node.  Each agent therefore falls back to a plain
``import protocol`` when the relative import is unavailable.
"""
