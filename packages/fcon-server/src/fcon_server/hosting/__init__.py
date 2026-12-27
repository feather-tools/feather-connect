"""The supervisor's side of the host boundary (#42 point 6; #49 build 4): starting a package host, and one read task through it.

`process` starts a host with nothing of the server's in its environment and classes how it
ended; `session` runs a read task through it, checking each block again and writing it fenced by
the task's lease; `calls` answers a budgeted task's asks for calls (call-budgets). The workers (#45) own the hosts' lives: how many, when to stop or restart one,
the time limit and the crash count. The host's own side is `fcon_sdk.boundary`.
"""
