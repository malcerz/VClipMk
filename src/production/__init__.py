"""P7/P7.1 production layer shared by the simple and the advanced interface.

  acestep.py   ACE-Step JSON import (§9)
  state.py     persistent per-project production state: 4 stages, acceptance kinds, dirty tracking, task queue
  projects.py  new / open / recent / duplicate / disk usage / export (§10), app-level UI state (P7.1 §5)
  orchestrator.py  automatic / semi-automatic / manual P1–P7 pipeline over the existing engines (§8)
"""
