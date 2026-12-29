"""Warstwa usługowa pdf2md (E14): kolejka zadań i jej wykonawca, bez Qt i bez Click.

- :mod:`pdf2md.service.jobs` — model zadania i trwała kolejka (``JobStore``): dodawanie,
  odczyt, anulowanie, czyszczenie;
- :mod:`pdf2md.service.worker` — wykonawca (``Worker``): pętla pracy, zatrzymanie, postęp;
- :mod:`pdf2md.service.lease` — wyłączna własność wykonawcy dla bazy (``WorkerLease``);
- :mod:`pdf2md.service.gate` — bramka zasobów dla ciężkich silników (``ResourceGate``);
- :mod:`pdf2md.service.runner` — wykonanie zadania przez ``Converter`` (``ConversionRunner``).

Przykład uruchomienia: dokumentacja :mod:`pdf2md.service.worker`.
"""

from pdf2md.service.gate import AlwaysAllowGate, CommandGate, GateDecision, ResourceGate
from pdf2md.service.jobs import TERMINAL_STATES, Job, JobState, JobStore
from pdf2md.service.lease import LeaseRequiredError, WorkerAlreadyRunningError, WorkerLease
from pdf2md.service.runner import ConversionRunner
from pdf2md.service.worker import JobCancelled, JobContext, JobRunner, Worker

__all__ = [
    "TERMINAL_STATES",
    "AlwaysAllowGate",
    "CommandGate",
    "ConversionRunner",
    "GateDecision",
    "Job",
    "JobCancelled",
    "JobContext",
    "JobRunner",
    "JobState",
    "JobStore",
    "LeaseRequiredError",
    "ResourceGate",
    "Worker",
    "WorkerAlreadyRunningError",
    "WorkerLease",
]
