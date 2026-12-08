"""Production deployment: one release runs every state.

``releases`` makes a staged release current and ``release_checks`` proves each source under it;
``worker`` runs the collection cycle; ``lifecycle`` registers, promotes and certifies sources;
``activation`` moves the public dashboard; ``catalog_edits`` and ``county_imports`` are the
operator's other edits; ``production`` reaches the host's database and services.
"""
