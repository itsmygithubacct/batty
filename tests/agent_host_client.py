"""Surviving PTY child proves ancestry and route refresh for agent context."""
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
from kilix_agent_host import Client, HostError
path=Path(sys.argv[1]); counter=0
while True:
    context=Client().context()
    try:
        Client(caller_pane=context['caller']['pane_id']+999).context()
        spoof_rejected=False
    except HostError:
        spoof_rejected=True
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'context':context,'counter':counter,'spoof_rejected':spoof_rejected}))
    temporary.replace(path)
    if not sys.stdin.readline():break
    counter+=1
