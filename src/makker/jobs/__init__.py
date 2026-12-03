"""Jobs: work that outlives one tool call.

A process job is an external command, run by ``runner`` so that how it ended is
on disk whoever is still there to read it. An eval job is a REPL call that
outlived its bounded wait. ``manager.Jobs`` is the session's view of both.
"""
