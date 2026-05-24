"""
api/server.py
-------------
Servidor FastAPI.

Endpoints:
  GET  /              Dashboard web (tiempo real via WebSocket)
  GET  /3d            Visualizador 3D standalone
  GET  /api/scan      Última medición (JSON)
  GET  /api/config    Configuración actual del silo
  POST /api/config    Actualizar densidad en caliente
  GET  /api/status    Estado del sistema (conexión, calibración, etc.)
  WS   /ws            Stream de mediciones en tiempo real
"""

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from core.processor import process_scan, MeasurementResult
from core.silo_config import SiloConfig
from core.calibration import load_calibration
from dashboard.html_page import build_dashboard_html

_BASE_DIR        = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_VISUALIZER_PATH = os.path.join(_BASE_DIR, "silo_3d_visualizer.html")


class ConfigUpdate(BaseModel):
    bulk_density:     Optional[float] = None
    publish_interval: Optional[float] = None  # segundos entre actualizaciones (default 60)
    average_window:   Optional[int]   = None  # scans a promediar (default 20)


class AppState:
    def __init__(self, config: SiloConfig, real_mode: bool = False):
        self.config    = config
        self.real_mode = real_mode
        self.latest:   Optional[MeasurementResult] = None
        self.lock      = threading.Lock()
        self.clients:  list = []
        self.loop:     Optional[asyncio.AbstractEventLoop] = None
        self.scan_count = 0
        self.last_scan_ts:     Optional[float] = None
        self.last_publish_ts:  Optional[float] = None  # última vez que se envió al WS
        self.started_at = time.time()

        # Buffer de promedio móvil — acumula los últimos N resultados
        # y publica el promedio cada PUBLISH_INTERVAL segundos
        self.AVERAGE_WINDOW   = 20    # scans a promediar (~30 segundos a 1.5s/scan)
        self.PUBLISH_INTERVAL = 60.0  # segundos entre actualizaciones al cliente
        self.results_buffer: list = []  # lista de MeasurementResult recientes


def create_app(sensor, config: SiloConfig,
               real_mode: bool = False) -> FastAPI:

    app   = FastAPI(title="LiDAR Silo Monitor", version="2.0.0")
    state = AppState(config=config, real_mode=real_mode)

    # ── Ciclo de vida ─────────────────────────────────────────────────────────

    @app.on_event("startup")
    async def startup():
        state.loop = asyncio.get_event_loop()

        # Iniciar el sensor en hilo de fondo PRIMERO — no bloquear el event loop
        # En modo real, get_scan() bloquea esperando UDP → no llamar desde asyncio
        sensor.start(callback=lambda pts: _on_scan(pts, state))
        print(f"[Server] Sensor iniciado — esperando primer scan...")

        # En modo simulación, obtener primer scan de forma no bloqueante
        if not real_mode:
            try:
                first_pts = sensor.get_scan()
                if first_pts is not None and len(first_pts) > 0:
                    result = process_scan(first_pts, state.config,
                                          apply_offset=False)
                    if result:
                        with state.lock:
                            state.latest = result
                            state.scan_count += 1
                            state.last_scan_ts = time.time()
                        print(f"[Server] Primer scan simulado: "
                              f"nivel={result.level_m:.3f}m "
                              f"pts={result.plane.total_count}")
            except Exception as e:
                print(f"[Server] Primer scan simulado fallido: {e}")

    @app.on_event("shutdown")
    async def shutdown():
        sensor.stop()

    # ── Endpoints HTTP ────────────────────────────────────────────────────────

    @app.get("/", response_class=HTMLResponse)
    async def dashboard():
        return build_dashboard_html()

    @app.get("/3d", response_class=HTMLResponse)
    async def visualizer_3d():
        try:
            with open(_VISUALIZER_PATH, "r", encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return HTMLResponse(
                "<h2>Archivo no encontrado</h2>"
                "<p>Copia <code>silo_3d_visualizer.html</code> "
                "junto a <code>main.py</code></p>",
                status_code=404
            )

    @app.get("/api/scan")
    async def get_scan():
        with state.lock:
            result = state.latest
        if result is None:
            return {"status": "waiting", "data": None}
        return {"status": "ok", "data": _result_to_dict(result, state.config)}

    @app.get("/api/config")
    async def get_config():
        c = state.config
        return {
            "total_height":        c.total_height,
            "rect_width":          c.rect_width,
            "rect_height":         c.rect_height,
            "hopper_height":       c.hopper_height,
            "hopper_base_bottom":  c.hopper_base_bottom,
            "bulk_density":        c.bulk_density,
            "max_volume":          round(c.total_volume, 3),
            "vol_hopper":          round(c.volume_hopper_full, 3),
            "sensor_x":            c.sensor_x,
            "sensor_y":            c.sensor_y,
            "sensor_z":            c.sensor_z,
            "publish_interval":    state.PUBLISH_INTERVAL,
            "average_window":      state.AVERAGE_WINDOW,
        }

    @app.post("/api/config")
    async def update_config(update: ConfigUpdate):
        if update.bulk_density     is not None:
            state.config.bulk_density = update.bulk_density
        if update.publish_interval is not None:
            state.PUBLISH_INTERVAL = max(5.0, update.publish_interval)
        if update.average_window   is not None:
            state.AVERAGE_WINDOW = max(1, min(120, update.average_window))
        return {"status": "updated",
                "bulk_density":     state.config.bulk_density,
                "publish_interval": state.PUBLISH_INTERVAL,
                "average_window":   state.AVERAGE_WINDOW}

    # ── Archivo de registros de calibración ──────────────────────────────────
    REGISTROS_FILE = Path(__file__).parent.parent / "registros_calibracion.json"

    def _load_registros() -> list:
        if REGISTROS_FILE.exists():
            try:
                return json.loads(REGISTROS_FILE.read_text(encoding='utf-8'))
            except Exception:
                return []
        return []

    def _save_registros(registros: list):
        REGISTROS_FILE.write_text(
            json.dumps(registros, ensure_ascii=False, indent=2),
            encoding='utf-8'
        )

    @app.post("/api/registros")
    async def guardar_registro(registro: dict):
        """Guarda un registro de calibración en disco."""
        registros = _load_registros()
        registro["ts_server"] = time.strftime("%Y-%m-%d %H:%M:%S")
        registros.append(registro)
        _save_registros(registros)
        return {"status": "ok", "total": len(registros),
                "archivo": str(REGISTROS_FILE)}

    @app.get("/api/registros")
    async def obtener_registros():
        """Devuelve todos los registros guardados."""
        registros = _load_registros()
        return {"status": "ok", "total": len(registros), "registros": registros}

    @app.delete("/api/registros/{registro_id}")
    async def eliminar_registro(registro_id: int):
        """Elimina un registro por su id."""
        registros = _load_registros()
        registros = [r for r in registros if r.get("id") != registro_id]
        _save_registros(registros)
        return {"status": "ok", "total": len(registros)}

    @app.get("/api/registros/exportar")
    async def exportar_registros():
        """Descarga el archivo JSON completo de registros."""
        from fastapi.responses import FileResponse
        if not REGISTROS_FILE.exists():
            return {"status": "sin_registros"}
        return FileResponse(
            path=str(REGISTROS_FILE),
            filename=f"silo_registros_{time.strftime('%Y%m%d')}.json",
            media_type="application/json"
        )

    @app.get("/api/status")
    async def get_status():
        cal    = load_calibration()
        uptime = int(time.time() - state.started_at)
        with state.lock:
            result = state.latest
        return {
            "mode":           "real" if state.real_mode else "simulation",
            "calibrated":     cal is not None,
            "calibration_ts": cal.get("timestamp") if cal else None,
            "scan_count":     state.scan_count,
            "last_scan_ago":  round(time.time() - state.last_scan_ts, 1)
                              if state.last_scan_ts else None,
            "uptime_s":       uptime,
            "last_level_m":   round(float(result.level_m), 3) if result else None,
            "last_points":    int(result.plane.total_count)    if result else None,
            "last_inliers":   int(result.plane.inlier_count)   if result else None,
            "last_rmse":      round(float(result.plane.rmse), 4) if result else None,
        }

    @app.get("/api/raw")
    async def get_raw():
        """
        Diagnóstico: estadísticas de los puntos del último scan (ya transformados).
        Incluye histograma de alturas Z para ver dónde se concentran los puntos.
        """
        with state.lock:
            result = state.latest
        if result is None:
            return {"status": "waiting"}
        pts = result.point_cloud
        if len(pts) == 0:
            return {"status": "no_points"}

        zc = pts[:, 2]
        # Histograma de Z en franjas de 1m desde 0 hasta total_height
        Ht = state.config.total_height
        bins = {}
        for lo in range(0, int(Ht) + 1):
            hi = lo + 1
            count = int(np.sum((zc >= lo) & (zc < hi)))
            if count > 0:
                bins[f"{lo}-{hi}m"] = count

        return {
            "status":        "ok",
            "n_points":      len(pts),
            "x_range":       [round(float(pts[:,0].min()),3), round(float(pts[:,0].max()),3)],
            "y_range":       [round(float(pts[:,1].min()),3), round(float(pts[:,1].max()),3)],
            "z_range":       [round(float(zc.min()),3), round(float(zc.max()),3)],
            "z_mean":        round(float(zc.mean()),3),
            "z_median":      round(float(np.median(zc)),3),
            "z_histograma":  bins,
            "sensor_z":      round(state.config.sensor_z, 3),
            "tilt_deg":      state.config.tilt_deg,
            "tilt_dir":      state.config.tilt_dir,
            "real_mode":     state.real_mode,
        }

    @app.get("/api/raw_crudo")
    async def raw_crudo():
        """
        Estadísticas de los puntos CRUDOS del sensor (sin transformar).
        Clave para diagnosticar la geometría del montaje inclinado.
        """
        raw = getattr(state, 'last_raw_points', None)
        if raw is None or len(raw) == 0:
            return {"status": "sin_datos"}
        # Histograma de cada eje crudo en franjas
        def hist(vals, lo, hi, step):
            b = {}
            v = lo
            while v < hi:
                c = int(np.sum((vals >= v) & (vals < v+step)))
                if c > 0: b[f"{v:.1f}_{v+step:.1f}"] = c
                v += step
            return b
        return {
            "status":   "ok",
            "n_points": int(len(raw)),
            "x_range":  [round(float(raw[:,0].min()),3), round(float(raw[:,0].max()),3)],
            "y_range":  [round(float(raw[:,1].min()),3), round(float(raw[:,1].max()),3)],
            "z_range":  [round(float(raw[:,2].min()),3), round(float(raw[:,2].max()),3)],
            "x_cruda_hist": hist(raw[:,0], -4, 2, 0.5),
            "z_cruda_hist": hist(raw[:,2], -4, 4, 1.0),
        }

    # ── WebSocket ─────────────────────────────────────────────────────────────

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket):
        await ws.accept()
        state.clients.append(ws)
        try:
            # Enviar datos actuales inmediatamente al conectarse
            with state.lock:
                result  = state.latest
                pub_ts  = state.last_publish_ts
                pub_int = state.PUBLISH_INTERVAL
            if result:
                d = _result_to_dict(result, state.config)
                # Agregar tiempo restante para la próxima actualización
                if pub_ts:
                    next_in = max(0, int(pub_int - (time.time() - pub_ts)))
                else:
                    next_in = int(pub_int)
                d["next_update_in"] = next_in
                d["publish_interval"] = int(pub_int)
                await ws.send_text(json.dumps(d))

            # Mantener conexión viva con ping que incluye countdown
            while True:
                await asyncio.sleep(5)
                with state.lock:
                    pub_ts  = state.last_publish_ts
                    pub_int = state.PUBLISH_INTERVAL
                next_in = max(0, int(pub_int - (time.time() - pub_ts))) if pub_ts else int(pub_int)
                await ws.send_text(json.dumps({
                    "type": "ping",
                    "next_update_in": next_in,
                    "publish_interval": int(pub_int),
                }))
        except (WebSocketDisconnect, Exception):
            pass
        finally:
            if ws in state.clients:
                state.clients.remove(ws)

    return app


# ─── Callback del sensor ──────────────────────────────────────────────────────

def _on_scan(raw_points: np.ndarray, state: AppState):

    n_raw = len(raw_points) if raw_points is not None else 0

    # Guardar puntos crudos (sin transformar) para diagnóstico de geometría
    if raw_points is not None and len(raw_points) > 0:
        state.last_raw_points = raw_points.copy()

    result = process_scan(
        raw_points, state.config,
        apply_offset=state.real_mode
    )

    if result is None:
        if raw_points is not None and len(raw_points) > 0:
            z_vals = raw_points[:, 2]
            print(f"[Scan] ⚠ Sin resultado — raw={n_raw}pts "
                  f"Z_rango=[{z_vals.min():.2f}, {z_vals.max():.2f}]m")
        return

    now = time.time()

    with state.lock:
        state.scan_count += 1
        state.last_scan_ts = now

        # Acumular en buffer de promedio móvil
        state.results_buffer.append(result)
        if len(state.results_buffer) > state.AVERAGE_WINDOW:
            state.results_buffer.pop(0)

        # Calcular promedio del buffer
        averaged = _average_results(state.results_buffer, state.config)
        state.latest = averaged

        # Log cada 10 scans
        if state.scan_count % 10 == 1:
            n_buf = len(state.results_buffer)
            print(f"[Scan #{state.scan_count}] "
                  f"nivel={result.level_m:.3f}m  "
                  f"promedio({n_buf})={averaged.level_m:.3f}m  "
                  f"fill={averaged.fill_pct:.1f}%  "
                  f"RMSE={result.plane.rmse:.4f}m")

        # Publicar al WebSocket cada PUBLISH_INTERVAL segundos
        # El primer scan siempre se publica inmediatamente
        should_publish = (
            state.last_publish_ts is None or
            (now - state.last_publish_ts) >= state.PUBLISH_INTERVAL
        )

        if should_publish:
            state.last_publish_ts = now
            publish_result = averaged
        else:
            publish_result = None

    if publish_result and state.loop and state.clients:
        d = _result_to_dict(publish_result, state.config)
        d["next_update_in"]   = int(state.PUBLISH_INTERVAL)
        d["publish_interval"] = int(state.PUBLISH_INTERVAL)
        payload = json.dumps(d)
        asyncio.run_coroutine_threadsafe(
            _broadcast(payload, state.clients),
            state.loop,
        )
        print(f"[Publish] Datos enviados al cliente: "
              f"nivel={publish_result.level_m:.3f}m "
              f"fill={publish_result.fill_pct:.1f}% "
              f"clientes={len(state.clients)}")

    # Publicar via MQTT si está configurado (independiente del intervalo WebSocket)
    # MQTT publica cada scan promediado para mantener el broker actualizado
    if should_publish:
        try:
            mqtt_pub = getattr(state.app_ref, 'mqtt_pub', None) if hasattr(state, 'app_ref') else None
            if mqtt_pub and mqtt_pub.connected:
                mqtt_pub.publish_measurement(averaged, state.config)
        except Exception:
            pass


def _average_results(buffer: list, config: SiloConfig) -> "MeasurementResult":
    """
    Calcula el promedio de los últimos N resultados del buffer.
    Promedia: level_m, fill_pct, volume_m3, mass_kg, mass_ton, plane.rmse
    Usa el último scan para la nube de puntos (para visualización actual).
    """
    from core.processor import MeasurementResult, PlaneResult, CakingAlert

    if len(buffer) == 1:
        return buffer[0]

    # Promediar métricas numéricas
    avg_level   = float(np.mean([r.level_m    for r in buffer]))
    avg_fill    = float(np.mean([r.fill_pct   for r in buffer]))
    avg_vol     = float(np.mean([r.volume_m3  for r in buffer]))
    avg_mass_kg = float(np.mean([r.mass_kg    for r in buffer]))
    avg_mass_t  = float(np.mean([r.mass_ton   for r in buffer]))
    avg_rmse    = float(np.mean([r.plane.rmse for r in buffer]))
    avg_a       = float(np.mean([r.plane.a    for r in buffer]))
    avg_b       = float(np.mean([r.plane.b    for r in buffer]))

    # Recalcular volumen desde el nivel promedio
    avg_vol     = config.volume_at_level(avg_level)
    avg_mass_kg = avg_vol * config.bulk_density
    avg_mass_t  = avg_mass_kg / 1000.0
    avg_fill    = (avg_vol / config.total_volume) * 100.0

    zone = "hopper" if avg_level <= config.hopper_junction_z else "rectangular"

    plane = PlaneResult(
        a=avg_a, b=avg_b, c=avg_level,
        rmse=avg_rmse,
        inlier_count=buffer[-1].plane.inlier_count,
        total_count=buffer[-1].plane.total_count,
    )

    # Usar el caking del último scan (diagnóstico más reciente)
    caking = buffer[-1].caking

    return MeasurementResult(
        level_m    = avg_level,
        fill_pct   = avg_fill,
        volume_m3  = avg_vol,
        mass_kg    = avg_mass_kg,
        mass_ton   = avg_mass_t,
        plane      = plane,
        point_cloud  = buffer[-1].point_cloud,
        inlier_cloud = buffer[-1].inlier_cloud,  # inliers del último scan
        zone       = zone,
        caking     = caking,
    )


async def _broadcast(payload: str, clients: list):
    dead = []
    for ws in clients:
        try:
            await ws.send_text(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        if ws in clients:
            clients.remove(ws)


# ─── Serialización ────────────────────────────────────────────────────────────

def _result_to_dict(result: MeasurementResult, config: SiloConfig) -> dict:
    # Enviar los inliers del plano RANSAC al visualizador
    # Son exactamente los puntos de la superficie del producto identificados
    # por el algoritmo — sin paredes, sin techo, sin outliers
    pts = result.inlier_cloud
    MAX_PTS = 2000
    if len(pts) > MAX_PTS:
        idx = np.random.choice(len(pts), MAX_PTS, replace=False)
        pts = pts[idx]

    return {
        "type":      "measurement",
        "ts":        time.strftime("%H:%M:%S"),
        "zone":      result.zone,
        "level_m":   round(float(result.level_m),   3),
        "fill_pct":  round(float(result.fill_pct),  1),
        "volume_m3": round(float(result.volume_m3), 3),
        "mass_kg":   round(float(result.mass_kg),   1),
        "mass_ton":  round(float(result.mass_ton),  3),
        "plane": {
            "a":            round(float(result.plane.a),    5),
            "b":            round(float(result.plane.b),    5),
            "c":            round(float(result.plane.c),    3),
            "rmse":         round(float(result.plane.rmse), 4),
            "inlier_count": int(result.plane.inlier_count),
            "total_count":  int(result.plane.total_count),
        },
        "config": {
            "total_height":       config.total_height,
            "rect_width":         config.rect_width,
            "rect_height":        config.rect_height,
            "hopper_height":      config.hopper_height,
            "hopper_base_bottom": config.hopper_base_bottom,
            "sensor_x":           config.sensor_x,
            "sensor_y":           config.sensor_y,
            "bulk_density":       config.bulk_density,
            "max_volume":         round(config.total_volume,      3),
            "vol_hopper":         round(config.volume_hopper_full, 3),
        },
        "points_flat": pts.flatten().astype(float).tolist(),
    }
