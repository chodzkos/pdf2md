"""Warstwa usługowa pdf2md (E14): kolejka zadań niezależna od Qt i Click.

Opis API i przykład użycia: :mod:`pdf2md.service.jobs`.
"""

from pdf2md.service.jobs import Job, JobState, JobStore

__all__ = ["Job", "JobState", "JobStore"]
