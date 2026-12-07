"""Local web server: REST commands, a WebSocket that pushes status ten times
a second, and the browser GUI as static files. Listens on 127.0.0.1 only."""
from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .controller import Controller, UserError
from .gcode import MOTION, Kind
from .machine import list_ports

WWW = Path(__file__).parent / "www"


def create_app(ctl: Controller) -> FastAPI:
    app = FastAPI(title="isomill")

    def call(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except UserError as e:
            raise HTTPException(400, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/status")
    def status(log: int = 0):
        return ctl.status(log)

    @app.get("/api/ports")
    def ports():
        return list_ports()

    @app.post("/api/connect")
    def connect(port: str = Body("", embed=True)):
        call(ctl.connect, port or None)
        return {"ok": True, "port": ctl.port}

    @app.post("/api/disconnect")
    def disconnect():
        ctl.disconnect()
        return {"ok": True}

    @app.post("/api/jog/start")
    def jog_start(x: int = Body(0), y: int = Body(0), z: int = Body(0), feed: float = Body(0)):
        call(ctl.jog_start, x, y, z, feed or None)
        return {"ok": True}

    @app.post("/api/jog/stop")
    def jog_stop():
        ctl.jog_stop()
        return {"ok": True}

    @app.post("/api/jog/step")
    def jog_step(x: float = Body(0), y: float = Body(0), z: float = Body(0), feed: float = Body(0)):
        call(ctl.jog_step, x, y, z, feed or None)
        return {"ok": True}

    @app.post("/api/zero")
    def zero(x: bool = Body(False), y: bool = Body(False), z: bool = Body(False)):
        call(ctl.zero, x, y, z)
        return {"ok": True}

    @app.post("/api/set-coordinate")
    def set_coordinate(axis: str = Body(...), value: float = Body(...)):
        if axis.lower() not in ("x", "y", "z"):
            raise HTTPException(400, "axis must be x, y or z")
        call(ctl.set_work_coordinate, axis, value)
        return {"ok": True}

    @app.post("/api/wcs")
    def wcs(name: str = Body(..., embed=True)):
        call(ctl.select_wcs, name)
        return {"ok": True}

    @app.post("/api/machine-zero")
    def machine_zero(x: bool = Body(False), y: bool = Body(False), z: bool = Body(False)):
        call(ctl.set_machine_zero, x, y, z)
        return {"ok": True}

    @app.post("/api/goto-zero")
    def goto_zero():
        call(ctl.go_to_zero)
        return {"ok": True}

    @app.post("/api/goto")
    def goto(x: float | None = Body(None), y: float | None = Body(None), z: float | None = Body(None),
             machine: bool = Body(False)):
        call(ctl.go_to, x, y, z, machine)
        return {"ok": True}

    @app.post("/api/spindle")
    def spindle(on: bool = Body(..., embed=True)):
        call(ctl.set_spindle, on)
        return {"ok": True}

    @app.post("/api/stop")
    def stop():
        ctl.stop()
        return {"ok": True}

    @app.post("/api/alarm/clear")
    def clear_alarm():
        ctl.clear_alarm()
        return {"ok": True}

    @app.post("/api/job/load")
    def job_load(name: str = Body(...), text: str = Body(...)):
        return call(ctl.load_program, name, text)

    @app.get("/api/job/program")
    def job_program():
        p = ctl.program
        if p is None:
            return {"loaded": False}
        # Toolpath for drawing: [x0, y0, x1, y1, rapid?1:0, line] per motion move, work mm.
        segs = []
        cx = cy = 0.0
        first = True
        for m in p.moves:
            if m.kind in MOTION:
                if not first and (m.x != cx or m.y != cy):
                    segs.append([round(cx, 4), round(cy, 4), round(m.x, 4), round(m.y, 4),
                                 1 if m.kind is Kind.RAPID else 0, m.line])
                cx, cy, first = m.x, m.y, False
        return {"loaded": True, **p.summary(), "segments": segs, "text": "\n".join(p.lines),
                "estimate": ctl.estimate_s}

    @app.post("/api/job/start")
    def job_start(from_line: int = Body(1, embed=True)):
        call(ctl.start_job, from_line)
        return {"ok": True}

    @app.post("/api/job/pause")
    def job_pause():
        ctl.pause()
        return {"ok": True}

    @app.post("/api/job/resume")
    def job_resume():
        call(ctl.resume)
        return {"ok": True}

    @app.post("/api/override")
    def override(percent: float = Body(..., embed=True)):
        ctl.set_override(percent)
        return {"ok": True}

    @app.post("/api/contact-test")
    def contact_test():
        return {"closed": call(ctl.contact_test)}

    @app.post("/api/probe/z")
    def probe_z():
        call(ctl.probe_z)
        return {"ok": True}

    @app.post("/api/probe/edge")
    def probe_edge(direction: str = Body(...), max_mm: float = Body(0)):
        call(ctl.probe_edge, direction, max_mm or None)
        return {"ok": True}

    @app.post("/api/probe/corner")
    def probe_corner(corner: str = Body(...), max_mm: float = Body(0)):
        call(ctl.probe_corner, corner, max_mm or None)
        return {"ok": True}

    @app.post("/api/probe/hole")
    def probe_hole(axes: str = Body("XY"), set: bool = Body(False), x: float = Body(0.0), y: float = Body(0.0),
                   max_mm: float = Body(0)):
        call(ctl.probe_hole, axes, x if set else None, y if set else None, max_mm or None)
        return {"ok": True}

    @app.post("/api/probe/edge/zero")
    def edge_zero():
        call(ctl.set_edge_zero)
        return {"ok": True}

    @app.post("/api/map/probe")
    def map_probe(x0: float = Body(...), y0: float = Body(...), x1: float = Body(...), y1: float = Body(...),
                  spacing: float = Body(0), mode: str = Body("grid")):
        call(ctl.probe_map, x0, y0, x1, y1, spacing or None, mode)
        return {"ok": True}

    @app.get("/api/map/files")
    def map_files():
        return ctl.probe_files_info()

    @app.post("/api/map/files/add")
    def map_files_add(name: str = Body(...), text: str = Body(...)):
        return call(ctl.add_probe_file, name, text)

    @app.post("/api/map/files/clear")
    def map_files_clear():
        ctl.clear_probe_files()
        return ctl.probe_files_info()

    @app.post("/api/map/drop")
    def map_drop(i: int = Body(...), j: int = Body(...)):
        call(ctl.drop_map_point, i, j)
        return {"ok": True}

    @app.get("/api/map")
    def map_get():
        if ctl.map is None:
            return {"exists": False}
        return {"exists": True, "applied": ctl.map_applied, **ctl.map.to_dict()}

    @app.get("/api/map/csv", response_class=PlainTextResponse)
    def map_csv():
        if ctl.map is None:
            raise HTTPException(404, "no height map")
        return ctl.map.to_csv()

    @app.post("/api/map/load")
    def map_load(text: str = Body(..., embed=True)):
        call(ctl.load_map, text)
        return {"ok": True}

    @app.post("/api/map/apply")
    def map_apply(on: bool = Body(..., embed=True)):
        call(ctl.apply_map, on)
        return {"ok": True}

    @app.post("/api/map/clear")
    def map_clear():
        ctl.clear_map()
        return {"ok": True}

    @app.get("/api/settings")
    def settings_get():
        return ctl.s.to_dict()

    @app.post("/api/settings")
    def settings_set(data: dict = Body(...)):
        call(ctl.s.update, data)
        ctl.s.save()
        return ctl.s.to_dict()

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        last = 0
        try:
            while True:
                st = ctl.status(last)
                if st["log"]:
                    last = st["log"][-1]["id"]
                await socket.send_json(st)
                await asyncio.sleep(0.1)
        except (WebSocketDisconnect, RuntimeError):
            pass

    app.mount("/", StaticFiles(directory=WWW, html=True), name="www")
    return app
