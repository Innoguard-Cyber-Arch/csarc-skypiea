"""The local web GUI: reads and guarded writes.

:mod:`csarc_skypiea.gui.server` serves the static front end in ``static/``
and a small JSON API on ``127.0.0.1`` only. The front end draws the islands
with a vendored copy of Three.js; see ``static/vendor/three/manifest.json``.
"""
