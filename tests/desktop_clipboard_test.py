#!/usr/bin/env python3
"""Real desktop rich hub, file-manager clipboard, and private X11 endpoints."""
import os
from pathlib import Path
import sys
import tempfile
import time
ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'third_party/kilix-desktop/src'
sys.path[:0]=[str(SOURCE/'desktop'),str(SOURCE/'config')]
from kilix_sdk.clipboard import Content, CLEARED, Hub, SelectionBridge
from kilix_sdk.xapp import XAppSession

with tempfile.TemporaryDirectory(prefix='bt-desk-clip-') as directory:
    os.environ.update(KILIX_STORAGE_HOME=directory,KILIX_SESSION_HOME=directory,
        KILIX_DESKTOP_DIR=directory,GPU_TERMINAL_SETTINGS_FILE=directory+'/settings',KILIX_HOST_CLIP='0',
        KILIX_HOME=str(SOURCE),KILIX_CACHE_HOME=directory+'/cache',KILIX_DATA_HOME=directory+'/data',
        KILIX_CONFIG_HOME=directory+'/config',KILIX_STATE_DIRECTORY=directory+'/state')
    import main
    from apps.filemgr import FileWindow
    desk=main.Desk(size=(640,480),show_first_run_help=False)
    class Term:
        def __init__(self):self.writes=[]
        def write(self,value):self.writes.append(value)
    desk.term=Term();sink=[];desk.add_content_sink(sink.append)
    raw=Content({'image/png':b'\x89PNG\0\xff','text/uri-list':b'file:///tmp/space%20name\r\n'})
    desk.set_clipboard_content(raw);assert sink[-1] is raw and desk.clipboard=='' and not desk.term.writes
    desk.set_clipboard('hello');assert desk.clipboard_content.text=='hello' and desk.term.writes
    desk.set_clipboard_content(CLEARED);assert desk.term.writes[-1]=='\x1b]52;c;\x07'
    desk.term=None
    sessions=[];bridges=[];hub=Hub()
    try:
        for n in ('desk','app'):
            session=XAppSession('rich-'+n+'-'+str(os.getpid()),64,48);sessions.append(session)
            session.start_xvfb();session.connect()
        for session in sessions:bridges.append(SelectionBridge(desk,session.display,session.xauthority))
        def pump(predicate):
            end=time.monotonic()+5
            while time.monotonic()<end:
                for source in (desk,hub):
                    for callback in tuple(source.tick_hooks):callback()
                if predicate():return
                time.sleep(.002)
            raise AssertionError('desktop clipboard deadline')
        pump(lambda:all(not b._claim and b._owns_selection() for b in bridges))
        app=SelectionBridge(hub,sessions[0].display,sessions[0].xauthority);bridges.append(app)
        value=Content({'image/png':bytes(range(256))*800,'UTF8_STRING':'café 世界'.encode()})
        hub.set_clipboard_content(value)
        pump(lambda:desk.clipboard_content==value and bridges[1]._content==value and not bridges[1]._claim)
        assert desk.clipboard=='café 世界'
        # Native File Manager publishes and consumes the same rich file formats.
        source=Path(directory)/'source';source.mkdir();dest=Path(directory)/'dest';dest.mkdir()
        file=source/'unicode é.txt';file.write_text('payload')
        window=FileWindow(desk,str(dest));window._copy([{'data':str(file)}])
        assert desk.clipboard_content.files==('copy',(str(file),))
        window._paste();assert (dest/file.name).read_text()=='payload' and file.exists()
        (dest/file.name).unlink();window._cut([{'data':str(file)}]);window._paste()
        assert not file.exists() and (dest/file.name).exists() and desk.clipboard_content.files[1]==()
        print('PASS rich desktop hub, binary X11 mirror, text fallback and file-manager copy/cut/paste')
    finally:
        for bridge in reversed(bridges):bridge.close()
        for session in reversed(sessions):session.close()
