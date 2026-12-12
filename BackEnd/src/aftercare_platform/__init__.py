"""Platform layer of the v2 design (04a §2.7, §3): tenancy, the database, and (later)
events, the LLM gateway and questionnaires. Domain code may import from here; nothing
here imports a domain.

Named aftercare_platform, not platform as the design draws it, because BackEnd/src is
on sys.path ahead of the standard library and a top-level `platform` package would hide
the stdlib module that uuid, sqlite3's tooling and half our dependencies import.
"""
