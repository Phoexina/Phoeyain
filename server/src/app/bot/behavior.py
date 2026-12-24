"""Correlate one trigger and all of its model/tool continuations in local logs."""
from contextvars import ContextVar

current_run = ContextVar("phoeyain_behavior_run", default="")
