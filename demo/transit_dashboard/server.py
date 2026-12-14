"""Small local HTTP interface shared by the Birmingham and Town12 demos."""
from __future__ import annotations

import csv
import io
import json
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ASSETS = Path(__file__).parent / "web"
PUBLISHED_REPLAY = Path(__file__).parent / "baseline_data" / "comparison" / "replay.json.gz"
WEEKDAY_PATIENCE_NOTEBOOK = Path(__file__).parent / "notebooks" / "weekday_patience_calibration.ipynb"
FORECAST_OD = Path(__file__).parent / "baseline_data" / "weekday" / "forecast_od"


class DashboardHTTPServer(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR can let a second process bind an active listener.
    # Exclusive binding prevents that; on Unix retain normal restart behavior.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(service, host="127.0.0.1", port=8090):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, data, content_type="application/json; charset=utf-8", status=200, filename=None, content_encoding=None):
            if not isinstance(data, bytes):
                data = json.dumps(data, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if content_encoding:
                self.send_header("Content-Encoding", content_encoding)
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            service = self.server.service
            path = urlsplit(self.path).path
            try:
                if path == "/api/state":
                    self.send(service.state())
                elif path == "/api/progress":
                    self.send(service.progress())
                elif path == "/api/performance":
                    self.send(service.performance.snapshot())
                elif path == "/api/comparison":
                    source = Path(__file__).parent / "baseline_data" / "comparison" / "summary.json"
                    self.send(json.loads(source.read_text(encoding="utf-8")) if source.is_file()
                              else {"status": "unavailable", "message": "No paired comparison has been collected yet."})
                elif path == "/api/weekday_calibration":
                    source = Path(__file__).parent / "baseline_data" / "weekday_calibration.json"
                    self.send(json.loads(source.read_text(encoding="utf-8")) if source.is_file()
                              else {"status": "unavailable", "message": "The weekday calibration artifact has not been published."})
                elif path == "/api/replay/latest/status":
                    self.send({"available": PUBLISHED_REPLAY.is_file(),
                               "url": "/api/replay/latest",
                               "page": "/replay.html?latest=1"})
                elif path == "/api/replay/latest":
                    if PUBLISHED_REPLAY.is_file():
                        self.send(PUBLISHED_REPLAY.read_bytes(), content_encoding="gzip")
                    else:
                        self.send({"status": "unavailable", "message": "The latest weekday comparison replay has not been published."}, status=404)
                elif path in {"/api/bus_observations", "/api/mileage_audit"}:
                    relative = "bus_gps/summary.json" if path.endswith("bus_observations") else "comparison/mileage_breakdown.json"
                    source = Path(__file__).parent / "baseline_data" / relative
                    self.send(json.loads(source.read_text(encoding="utf-8")) if source.is_file() else {"status": "unavailable"})
                elif path == "/api/bus_analysis":
                    self.send(Path(__file__).with_name("BUS_GPS_ANALYSIS.md").read_bytes(), "text/plain; charset=utf-8", filename="BUS_GPS_ANALYSIS.md")
                elif path == "/api/carla":
                    after = parse_qs(urlsplit(self.path).query).get("after", [None])[0]
                    self.send(service.camera_preview(after))
                elif path == "/preview.js":
                    from utils.dashboard.preview import PREVIEW_SCRIPT
                    self.send(PREVIEW_SCRIPT.encode("utf-8"), "text/javascript; charset=utf-8")
                elif path == "/api/network":
                    self.send({"roads": service.roads, "label": service.network_label})
                elif path == "/api/service_zones":
                    self.send(self.server.service_zone_cache.response(service.stops, service.roads))
                elif path == "/api/export":
                    self.send(service.export(), filename="transit-experiment.json")
                elif path == "/api/results":
                    self.send(service.results(), filename="transit-results.json")
                elif path == "/api/requests.csv":
                    rows = (service.results().get("microtransit") or {}).get("waiting_time_samples", [])
                    stream = io.StringIO(newline="")
                    writer = csv.DictWriter(stream, fieldnames=["taxi_id", "request_id", "passengers", "waiting_seconds",
                                                               "generation_tick", "pickup_tick", "completion_tick", "status"])
                    writer.writeheader()
                    writer.writerows(rows)
                    self.send(stream.getvalue().encode("utf-8"), "text/csv; charset=utf-8", filename="transit-requests.csv")
                elif path == "/api/calibration":
                    self.send(service.calibration_export(),
                              filename="transit-calibration.json")
                elif path == "/api/demand_forecast":
                    query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    allowed = {"forecast_start", "horizon_days", "history_days", "validation_days"}
                    try:
                        if set(query) - allowed or any(len(values) != 1 for values in query.values()):
                            raise ValueError("Use one value per forecast_start, horizon_days, history_days or validation_days")
                        options = {key: int(values[0]) for key, values in query.items() if key != "forecast_start"}
                        if query.get("forecast_start", [""])[0]:
                            options["forecast_start"] = query["forecast_start"][0]
                        report = service.demand_forecast(**options)
                    except (ValueError, TypeError) as exc:
                        self.send({"error": str(exc)}, status=400)
                        return
                    self.send(report, filename="transit-demand-forecast.json")
                elif path == "/api/demand_forecast/od":
                    source = FORECAST_OD / "od_report.json"
                    self.send(json.loads(source.read_text(encoding="utf-8")) if source.is_file()
                              else {"status": "unavailable", "message": "Spatial forecast validation has not been prepared."})
                elif path == "/api/demand_forecast/od.png":
                    source = FORECAST_OD / "od_comparison.png"
                    if source.is_file():
                        self.send(source.read_bytes(), "image/png")
                    else:
                        self.send({"error": "Spatial forecast map unavailable"}, status=404)
                elif path == "/api/observations":
                    from .observations import load_observations
                    self.send(load_observations(), filename="transit-observations.json")
                elif path == "/api/reneging.ipynb":
                    from .observations import NOTEBOOK
                    self.send(NOTEBOOK.read_bytes(), "application/x-ipynb+json", filename=NOTEBOOK.name)
                elif path == "/api/weekday_patience.ipynb":
                    self.send(WEEKDAY_PATIENCE_NOTEBOOK.read_bytes(), "application/x-ipynb+json",
                              filename="weekday_patience_calibration.ipynb")
                elif path == "/api/export.csv":
                    rows = service.export()["history"]
                    stream = io.StringIO(newline="")
                    if rows:
                        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
                        writer.writeheader()
                        writer.writerows(rows)
                    self.send(stream.getvalue().encode("utf-8"), "text/csv; charset=utf-8", filename="transit-scores.csv")
                elif path in {"/", "/index.html", "/app.js", "/style.css", "/demand-grid.js",
                              "/replay.html", "/replay.js", "/replay.css"}:
                    filename = "index.html" if path == "/" else path.lstrip("/")
                    content_type = {"html": "text/html", "js": "text/javascript", "css": "text/css"}[filename.rsplit(".", 1)[1]]
                    self.send((ASSETS / filename).read_bytes(), content_type + "; charset=utf-8")
                else:
                    self.send({"error": "Not found"}, status=404)
            except Exception as exc:
                self.send({"error": str(exc)}, status=500)

        def do_POST(self):
            service = self.server.service
            try:
                # Dashboard is local. Block cross-origin web pages from commanding SIM.
                origin = self.headers.get("Origin")
                if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                    self.send({"error": "Cross-origin commands are disabled"}, status=403)
                    return
                if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
                    self.send({"error": "Use application/json"}, status=415)
                    return
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 20_000_000:
                    self.send({"error": "JSON body must be between 1 byte and 20 MB"}, status=413)
                    return
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("JSON body must be an object")
                path = urlsplit(self.path).path
                if path == "/api/scenario":
                    response = service.set_scenario(body)
                elif path == "/api/demand":
                    response = service.set_demand(body)
                elif path == "/api/demand_model":
                    response = service.set_demand_model(body)
                elif path == "/api/simulation_seed":
                    response = service.set_simulation_seed(body["seed"])
                elif path == "/api/service_strategy":
                    response = service.set_service_strategy(body)
                elif path == "/api/deploy":
                    response = service.deploy(body.get("taxi_count"))
                elif path == "/api/step":
                    response = service.step(body.get("seconds"), body.get("auto_dispatch", True),
                                            compact=bool(body.get("compact", False)))
                elif path == "/api/dispatch":
                    service.dispatch()
                    response = service.snapshot()
                elif path == "/api/refresh":
                    response = service.snapshot()
                elif path == "/api/select_vehicle":
                    response = service.select_vehicle(body.get("vehicle_id"))
                elif path == "/api/stop_site":
                    response = service.evaluate_stop_site(body)
                else:
                    self.send({"error": "Not found"}, status=404)
                    return
                self.send(response)
            except (ValueError, KeyError, TypeError) as exc:
                self.send({"error": str(exc)}, status=400)
            except Exception as exc:
                self.send({"error": str(exc), "state": service.state()}, status=502)

    server = DashboardHTTPServer((host, port), Handler)
    from demo.transit_dashboard.helpers.transit_voronoi import ServiceZoneCache
    server.service_zone_cache = ServiceZoneCache()
    server.service = service
    server.daemon_threads = True
    return server


def serve(service, host="127.0.0.1", port=8090, server=None):
    # The CLI reserves the HTTP port before touching the simulator. Other demos
    # can still create and bind their server here, as before.
    if server is None:
        server = make_server(service, host, port)
    server.service = service
    print(f"{service.city} transit dashboard ({service.mode}): http://{host}:{server.server_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
