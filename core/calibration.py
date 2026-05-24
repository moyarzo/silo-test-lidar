"""
core/calibration.py
--------------------
Módulo de calibración con silo vacío.

Procedimiento:
  1. Correr: python calibrate.py
  2. El sistema recoge N scans con el silo vacío
  3. Calcula los offsets de posición del sensor (sensor_x, sensor_y)
     y el offset de altura (Z_offset) comparando los puntos del fondo
     con la geometría conocida del silo
  4. Guarda los resultados en calibration.json
  5. main.py carga calibration.json automáticamente al arrancar

El archivo calibration.json sobreescribe los valores por defecto de SiloConfig
solo para los campos calibrados, dejando la geometría fija intacta.
"""

import json
import time
import numpy as np
from pathlib import Path
from typing import Optional
from core.silo_config import SiloConfig

CALIBRATION_FILE = Path(__file__).parent.parent / "calibration.json"


# ─── Guardar / cargar calibración ────────────────────────────────────────────

def save_calibration(data: dict):
    with open(CALIBRATION_FILE, "w") as f:
        json.dump(data, f, indent=2)
    print(f"[Calibración] Guardada en {CALIBRATION_FILE}")


def load_calibration() -> Optional[dict]:
    if not CALIBRATION_FILE.exists():
        return None
    with open(CALIBRATION_FILE) as f:
        return json.load(f)


def apply_calibration(config: SiloConfig) -> SiloConfig:
    """
    Carga calibration.json y aplica los offsets al config.
    Si no existe el archivo, devuelve el config sin cambios.
    """
    cal = load_calibration()
    if cal is None:
        print("[Calibración] No se encontró calibration.json — usando valores por defecto")
        return config

    if "sensor_x"  in cal: config.sensor_x  = cal["sensor_x"]
    if "sensor_y"  in cal: config.sensor_y  = cal["sensor_y"]
    if "z_offset"  in cal: config.z_offset  = cal.get("z_offset", 0.0)
    if "bulk_density" in cal: config.bulk_density = cal["bulk_density"]
    if "azimuth_offset_deg" in cal:
        config.azimuth_offset_deg = cal["azimuth_offset_deg"]

    print(f"[Calibración] Cargada: sensor=({config.sensor_x:.3f}, {config.sensor_y:.3f}) "
          f"z_offset={config.z_offset:.4f}m "
          f"azimuth={config.azimuth_offset_deg:.1f}°")
    return config


# ─── Algoritmo de calibración ─────────────────────────────────────────────────

def calibrate_empty_silo(sensor, config: SiloConfig,
                          n_scans: int = 10) -> dict:
    """
    Ejecuta la calibración con el silo vacío.

    Con el silo completamente vacío, todos los puntos LiDAR deben
    caer en el fondo (Z ≈ 0) o en las paredes. El algoritmo:

    1. Recoge n_scans nubes de puntos
    2. Filtra los puntos que deberían ser el fondo (Z < umbral bajo)
    3. Ajusta un plano por mínimos cuadrados al fondo
    4. El término independiente del plano (c) es el z_offset real
    5. La inclinación (a, b) revela si el sensor no está perfectamente nivelado
    6. Calcula el centroide XY de los puntos del fondo para estimar
       la posición real del sensor en planta

    Retorna un dict con los valores calibrados listos para guardar.
    """
    print(f"\n{'='*55}")
    print(f"  CALIBRACIÓN CON SILO VACÍO")
    print(f"  Recolectando {n_scans} scans...")
    print(f"{'='*55}")

    all_points = []

    for i in range(n_scans):
        pts = sensor.get_scan()
        if pts is not None and len(pts) > 10:
            all_points.append(pts)
            print(f"  Scan {i+1}/{n_scans}: {len(pts)} puntos")
        else:
            print(f"  Scan {i+1}/{n_scans}: sin datos — reintentando...")
        time.sleep(0.5)

    if not all_points:
        raise RuntimeError("No se recibieron datos del sensor. "
                           "Verificar conexión Ethernet y dirección IP.")

    cloud = np.vstack(all_points)
    print(f"\n  Total puntos acumulados: {len(cloud)}")

    # ── Paso 1: estimar z_offset ──────────────────────────────────────────────
    # Con silo vacío, el percentil 5 de Z debería ser el fondo (Z=0 real)
    # cualquier diferencia es el z_offset de instalación del sensor
    z_vals = cloud[:, 2]
    z_floor_estimate = float(np.percentile(z_vals, 5))

    # Puntos candidatos al fondo: Z < z_floor + 0.3m
    floor_mask  = z_vals < (z_floor_estimate + 0.30)
    floor_pts   = cloud[floor_mask]

    print(f"  Puntos de fondo detectados: {len(floor_pts)}")

    z_offset = 0.0
    tilt_a   = 0.0
    tilt_b   = 0.0

    if len(floor_pts) >= 10:
        # Ajuste de plano al fondo: Z = a*X + b*Y + c
        A = np.column_stack([floor_pts[:, 0], floor_pts[:, 1],
                             np.ones(len(floor_pts))])
        try:
            coeffs, _, _, _ = np.linalg.lstsq(A, floor_pts[:, 2], rcond=None)
            tilt_a, tilt_b, c = coeffs
            # c debería ser 0.0 con silo vacío — la diferencia es el z_offset
            z_offset = float(c)
            rmse_floor = float(np.sqrt(np.mean(
                (floor_pts[:, 2] - (tilt_a * floor_pts[:, 0]
                                   + tilt_b * floor_pts[:, 1] + c)) ** 2
            )))
            print(f"  Plano del fondo: a={tilt_a:.5f} b={tilt_b:.5f} c={c:.4f}m")
            print(f"  RMSE fondo:      {rmse_floor:.4f}m")
        except Exception as e:
            print(f"  ⚠ No se pudo ajustar plano al fondo: {e}")

    # ── Paso 2: estimar posición XY del sensor ────────────────────────────────
    # Los puntos más alejados del centro en cada dirección corresponden
    # a reflexiones en las paredes — su distribución revela el centro real del silo
    # vs la posición del sensor.
    # Método: el centroide del extremo de los puntos en X e Y debería
    # coincidir con el centro del silo (0, 0). El desplazamiento es sensor_x, sensor_y.

    # Percentil 95 y 5 en X e Y
    x_max = float(np.percentile(cloud[:, 0], 95))
    x_min = float(np.percentile(cloud[:, 0], 5))
    y_max = float(np.percentile(cloud[:, 1], 95))
    y_min = float(np.percentile(cloud[:, 1], 5))

    # Centro geométrico detectado
    cx = (x_max + x_min) / 2.0
    cy = (y_max + y_min) / 2.0

    # Radio aparente detectado (debería ser ≈ rect_half = 1.74m)
    rx = (x_max - x_min) / 2.0
    ry = (y_max - y_min) / 2.0
    print(f"\n  Radio X detectado: {rx:.3f}m (esperado: {config.rect_half:.3f}m)")
    print(f"  Radio Y detectado: {ry:.3f}m (esperado: {config.rect_half:.3f}m)")
    print(f"  Centro XY detectado: ({cx:.3f}, {cy:.3f})m (esperado: 0, 0)")

    # La posición del sensor es el negativo del desplazamiento del centro
    sensor_x_cal = config.sensor_x - cx
    sensor_y_cal = config.sensor_y - cy

    # ── Paso 3: verificar ángulo azimutal ─────────────────────────────────────
    # Si el silo es cuadrado, los ejes de máxima dispersión deberían estar
    # alineados con X e Y. Si hay una rotación, aparece como ángulo del
    # eje principal de la nube (PCA).
    cov   = np.cov(cloud[:, :2].T)
    eigvals, eigvecs = np.linalg.eigh(cov)
    main_axis = eigvecs[:, np.argmax(eigvals)]
    az_offset = float(np.degrees(np.arctan2(main_axis[0], main_axis[1])))
    # Normalizar a [-45, 45] (el silo es simétrico cada 90°)
    az_offset = az_offset % 90
    if az_offset > 45:
        az_offset -= 90

    print(f"\n  Offset azimutal estimado: {az_offset:.2f}°")

    # ── Resumen ───────────────────────────────────────────────────────────────
    result = {
        "timestamp":          time.strftime("%Y-%m-%d %H:%M:%S"),
        "sensor_x":           round(sensor_x_cal, 4),
        "sensor_y":           round(sensor_y_cal, 4),
        "z_offset":           round(z_offset, 4),
        "tilt_a":             round(float(tilt_a), 6),
        "tilt_b":             round(float(tilt_b), 6),
        "azimuth_offset_deg": round(az_offset, 2),
        "bulk_density":       config.bulk_density,
        "n_scans":            n_scans,
        "n_points_total":     int(len(cloud)),
        "notes":              "Calibración automática con silo vacío",
    }

    print(f"\n{'='*55}")
    print(f"  RESULTADOS DE CALIBRACIÓN")
    print(f"  sensor_x:    {result['sensor_x']:+.4f} m")
    print(f"  sensor_y:    {result['sensor_y']:+.4f} m")
    print(f"  z_offset:    {result['z_offset']:+.4f} m")
    print(f"  tilt_a:      {result['tilt_a']:+.6f} (inclinación eje X)")
    print(f"  tilt_b:      {result['tilt_b']:+.6f} (inclinación eje Y)")
    print(f"  azimuth:     {result['azimuth_offset_deg']:+.2f}°")
    print(f"{'='*55}\n")

    return result


def print_calibration_report(cal: dict):
    """Imprime un resumen de la calibración cargada."""
    print(f"\n{'='*55}")
    print(f"  CALIBRACIÓN ACTIVA")
    print(f"  Fecha:       {cal.get('timestamp', 'desconocida')}")
    print(f"  sensor_x:    {cal.get('sensor_x', 0):+.4f} m")
    print(f"  sensor_y:    {cal.get('sensor_y', 0):+.4f} m")
    print(f"  z_offset:    {cal.get('z_offset', 0):+.4f} m")
    print(f"  azimuth:     {cal.get('azimuth_offset_deg', 0):+.2f}°")
    print(f"  Densidad:    {cal.get('bulk_density', 750)} kg/m³")
    print(f"  Scans usados:{cal.get('n_scans', '?')}")
    print(f"{'='*55}\n")
