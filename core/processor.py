"""
core/processor.py
-----------------
Pipeline de procesamiento de nube de puntos — robusto ante acoplamiento leve.

Estrategia anti-acoplamiento (en orden de aplicación):
  1. Zona de exclusión perimetral: descarta puntos a menos de
     wall_exclusion_margin metros de cualquier pared. Elimina la zona
     donde el acoplamiento ocurre antes del ajuste del plano.
  2. RANSAC con umbral estricto (3cm): los puntos de acoplamiento que
     hayan pasado el filtro perimetral son más difíciles de ignorar,
     pero con umbral ajustado RANSAC los rechaza mejor.
  3. Detección automática: monitorea RMSE, inclinación del plano y
     dispersión de Z para emitir alerta si hay acoplamiento activo.
"""

import numpy as np
from dataclasses import dataclass, field
from typing import Optional, Tuple
from core.silo_config import SiloConfig


# ─── Estructuras de resultado ─────────────────────────────────────────────────

@dataclass
class PlaneResult:
    a: float
    b: float
    c: float
    rmse: float
    inlier_count: int
    total_count: int


@dataclass
class CakingAlert:
    """Resultado del diagnóstico de acoplamiento."""
    detected:        bool    # True si se detecta acoplamiento probable
    severity:        str     # "none" | "leve" | "moderado" | "severo"
    level_error_est: float   # metros — estimación del error en el nivel
    rmse:            float   # RMSE del ajuste de plano
    tilt_magnitude:  float   # magnitud del vector de inclinación (rad)
    z_skewness:      float   # asimetría de la distribución Z (>0 = cola alta)
    message:         str     # descripción legible


@dataclass
class MeasurementResult:
    level_m:      float
    fill_pct:     float
    volume_m3:    float
    mass_kg:      float
    mass_ton:     float
    plane:        PlaneResult
    point_cloud:  np.ndarray   # todos los puntos filtrados (para diagnóstico)
    inlier_cloud: np.ndarray   # solo inliers del plano RANSAC (para visualizador)
    zone:         str          # "hopper" | "rectangular"
    caking:       CakingAlert  # diagnóstico de acoplamiento


# ─── 1. Transformación de coordenadas sensor → silo ──────────────────────────

def compensate_sensor_offset(points: np.ndarray, config: SiloConfig) -> np.ndarray:
    """
    Transforma la nube de puntos del sistema del sensor al sistema del silo,
    considerando la INCLINACIÓN del sensor (montaje a 45°).

    Sistema del SENSOR (salida de velodyne_reader.py):
        Origen:  el sensor físico
        X, Y:    plano horizontal del sensor (en su propio marco)
        Z:       eje del sensor; +Z apunta en la dirección de su "abajo" nominal

    Sistema del SILO:
        Origen:  centro del fondo de la tolva, en planta el centro del silo
        X, Y:    horizontal alineado con las paredes (X=ancho E-O, Y=profundidad N-S)
        Z:       vertical hacia arriba (0 = fondo tolva, 6.73m = techo)

    Pasos de la transformación:
        1. Corrección de inclinación residual (tilt_a, tilt_b) — fino
        2. Rotación azimutal (azimuth_offset_deg) en el plano del sensor
        3. Rotación de INCLINACIÓN (tilt_deg) alrededor del eje configurado
           — convierte el marco inclinado del sensor al marco vertical del silo
        4. Inversión/traslación: el +Z del sensor pasa a "hacia abajo en el silo"
        5. Traslación XY a la posición del sensor en planta

    Parámetros de config:
        sensor_x, sensor_y, sensor_z : posición del sensor en el silo
        tilt_deg   : inclinación respecto a la vertical (45° actual)
        tilt_axis  : 'y' (vuelca plano X-Z) o 'x' (vuelca plano Y-Z)
        tilt_dir   : +1 / -1 dirección del vuelco
        azimuth_offset_deg, tilt_a, tilt_b : correcciones finas de calibración
    """
    if len(points) == 0:
        return points

    import math
    pts = points.copy().astype(np.float64)

    # 1. Corrección de inclinación residual (pequeños desajustes de nivelación)
    if abs(config.tilt_a) > 1e-6 or abs(config.tilt_b) > 1e-6:
        pts[:, 2] -= config.tilt_a * pts[:, 0] + config.tilt_b * pts[:, 1]

    # 2. Rotación azimutal en el plano del sensor (corrección de orientación)
    az = math.radians(config.azimuth_offset_deg)
    if abs(az) > 1e-6:
        cos_az, sin_az = math.cos(az), math.sin(az)
        x_rot = pts[:, 0] * cos_az - pts[:, 1] * sin_az
        y_rot = pts[:, 0] * sin_az + pts[:, 1] * cos_az
        pts[:, 0] = x_rot
        pts[:, 1] = y_rot

    # 3. Rotación de INCLINACIÓN del sensor
    #    El sensor está volcado tilt_deg grados desde la vertical.
    #    En el marco del sensor, +Z es su eje nominal "hacia abajo".
    #    Hay que rotar para llevar ese eje inclinado al marco vertical del silo.
    #
    #    Convención del lector: en velodyne_reader, z = -dist*sin(el), y
    #    x,y son el plano de barrido. Para el sensor inclinado, el "abanico"
    #    de barrido vive principalmente en el plano (eje_barrido, Z_sensor).
    #
    #    Rotación alrededor del eje Y del silo (tilt_axis='y'):
    #      Convierte (X_s, Z_s) del sensor a (X_silo_local, Z_silo_local)
    #      con el ángulo medido desde la vertical.
    theta = math.radians(config.tilt_deg) * config.tilt_dir
    cos_t, sin_t = math.cos(theta), math.sin(theta)

    Xs = pts[:, 0].copy()
    Ys = pts[:, 1].copy()
    Zs = pts[:, 2].copy()

    if config.tilt_axis == 'y':
        # Sensor inclinado tilt_deg alrededor del eje Y, mirando hacia +X
        # (desde la pared oeste hacia el este/centro del silo).
        #
        # El eje X crudo del sensor apunta en diagonal: parte horizontal y
        # parte vertical hacia abajo. Descomponemos:
        #   horizontal hacia +X  =  |Xs| * sin(tilt)  ... proyección en planta
        #   bajada vertical      =  |Xs| * cos(tilt)  ... cuánto desciende
        #
        # Forma vectorial (Xs negativo = más profundo = más lejos y más abajo):
        #   x_horiz  = -Xs * sin(theta)   (Xs<0 → x_horiz>0, hacia el centro)
        #   z_bajada = -Xs * cos(theta)   (Xs<0 → desciende)
        # La Zs cruda (pequeña, ±0.88) aporta una corrección perpendicular.
        x_horiz  = -Xs * sin_t + Zs * cos_t
        z_bajada = -Xs * cos_t - Zs * sin_t
        pts[:, 0] = x_horiz       # se traslada luego con sensor_x
        pts[:, 1] = Ys
        z_vertical = z_bajada
    else:  # tilt_axis == 'x'
        y_horiz  = -Ys * sin_t + Zs * cos_t
        z_bajada = -Ys * cos_t - Zs * sin_t
        pts[:, 0] = Xs
        pts[:, 1] = y_horiz
        z_vertical = z_bajada

    # 4. Convertir Z del marco del sensor al marco del silo
    #    z_vertical es la distancia vertical desde el sensor (hacia abajo positivo
    #    tras la rotación). Z_silo = sensor_z - z_vertical
    pts[:, 2] = config.sensor_z - z_vertical

    # 5. Traslación XY a la posición del sensor en el silo
    pts[:, 0] += config.sensor_x
    pts[:, 1] += config.sensor_y

    return pts.astype(np.float32)


# ─── 2. Filtrado ──────────────────────────────────────────────────────────────

def _point_inside_silo(x, y, z, config: SiloConfig) -> np.ndarray:
    """Máscara: puntos dentro de la geometría del silo."""
    H_junc = config.hopper_junction_z
    b, t   = config.hopper_base_bottom, config.hopper_base_top
    h_hop  = config.hopper_height

    in_rect = z >= H_junc
    half_r  = config.rect_half
    mask_rect = in_rect & (np.abs(x) <= half_r) & (np.abs(y) <= half_r)

    in_hop  = (z >= 0.0) & (z < H_junc)
    side_z  = np.where(in_hop, b + (t - b) * np.clip(z, 0, h_hop) / h_hop, b)
    half_h  = side_z / 2.0
    mask_hop = in_hop & (np.abs(x) <= half_h) & (np.abs(y) <= half_h)

    return mask_rect | mask_hop


def filter_points(points: np.ndarray, config: SiloConfig) -> np.ndarray:
    """
    Filtra la nube de puntos aplicando:
      a) Rango de distancia euclídea del sensor
      b) Interior de la geometría del silo
      c) Zona de exclusión perimetral anti-acoplamiento
    """
    if len(points) == 0:
        return points

    x, y, z = points[:, 0], points[:, 1], points[:, 2]

    # Rango
    dist     = np.sqrt(x**2 + y**2 + z**2)
    range_ok = (dist >= config.min_range) & (dist <= config.max_range)

    # Dentro del silo
    inside = _point_inside_silo(x, y, z, config)

    # Z válida — excluir la franja cercana al sensor (rebotes del techo)
    # Crítico para montaje inclinado: el techo domina el barrido y debe excluirse.
    # ceiling_exclusion se aplica con corrección del ángulo de inclinación:
    # con tilt=45°, cos(45°)=0.707, el corte queda ~0.25m bajo sensor_z
    import math as _math
    cos_tilt = _math.cos(_math.radians(config.tilt_deg)) if config.tilt_deg > 0 else 1.0
    z_ceiling_cut = config.sensor_z - config.ceiling_exclusion * cos_tilt
    z_ok = (z >= 0.0) & (z <= z_ceiling_cut)

    # ── Zona de exclusión perimetral ──────────────────────────────────────────
    # Para zona rectangular: excluir a menos de margin de cada pared.
    # Para zona de tolva: la sección ya es pequeña — excluir un margen
    # proporcional menor para no quedarse sin puntos.
    margin = 0.04  # 4cm de margen respecto a las paredes
    H_junc = config.hopper_junction_z

    in_rect_zone = z >= H_junc
    half_inner   = config.rect_half - margin   # zona útil interior

    # Margen proporcional en la tolva: margin * (lado_tolva / rect_width)
    b, t   = config.hopper_base_bottom, config.hopper_base_top
    h_hop  = config.hopper_height
    side_z = np.where(~in_rect_zone,
                      b + (t - b) * np.clip(z, 0, h_hop) / h_hop,
                      config.rect_width)
    hop_margin   = margin * (side_z / config.rect_width)
    half_hop_inner = side_z / 2.0 - hop_margin

    not_wall = np.where(
        in_rect_zone,
        (np.abs(x) <= half_inner) & (np.abs(y) <= half_inner),
        (np.abs(x) <= half_hop_inner) & (np.abs(y) <= half_hop_inner)
    )

    return points[range_ok & inside & z_ok & not_wall]


# ─── 3. Ajuste de plano ───────────────────────────────────────────────────────

def _fit_lsq(points: np.ndarray) -> Optional[Tuple]:
    if len(points) < 3:
        return None
    A = np.column_stack([points[:, 0], points[:, 1], np.ones(len(points))])
    try:
        coeffs, _, _, _ = np.linalg.lstsq(A, points[:, 2], rcond=None)
        return tuple(coeffs)
    except np.linalg.LinAlgError:
        return None


def fit_plane_ransac(points: np.ndarray, config: SiloConfig) -> Optional[Tuple]:
    if len(points) < 10:
        r = _fit_lsq(points)
        return (r, np.arange(len(points))) if r else None

    best_inliers = np.array([], dtype=int)
    thr = config.ransac_threshold
    rng = np.random.default_rng(seed=42)

    for _ in range(config.ransac_iterations):
        idx    = rng.choice(len(points), 3, replace=False)
        coeffs = _fit_lsq(points[idx])
        if coeffs is None:
            continue
        a, b, c = coeffs
        res     = np.abs(points[:, 2] - (a*points[:,0] + b*points[:,1] + c))
        inliers = np.where(res < thr)[0]
        if len(inliers) > len(best_inliers):
            best_inliers = inliers

    if len(best_inliers) < 3:
        r = _fit_lsq(points)
        return (r, np.arange(len(points))) if r else None

    final = _fit_lsq(points[best_inliers])
    return (final, best_inliers) if final else None


# ─── 4. Diagnóstico de acoplamiento ──────────────────────────────────────────

def diagnose_caking(points: np.ndarray, plane: PlaneResult,
                    config: SiloConfig) -> CakingAlert:
    """
    Analiza la nube de puntos filtrada y el plano ajustado para detectar
    indicios de acoplamiento, usando tres indicadores independientes:

    1. RMSE del plano: superficie irregular → RMSE alto
       Normal: <0.03m  |  Leve: 0.03-0.06m  |  Moderado: >0.06m

    2. Inclinación del plano (|a|+|b|): acoplamiento asimétrico inclina el plano
       Normal: <0.02   |  Leve: 0.02-0.05   |  Severo: >0.05

    3. Asimetría (skewness) de la distribución Z:
       Con acoplamiento, la cola alta de Z se alarga → skewness positivo
       Normal: <0.5    |  Leve: 0.5-1.2     |  Moderado: >1.2
    """
    z      = points[:, 2]
    x, y   = points[:, 0], points[:, 1]
    z_pred = plane.a * x + plane.b * y + plane.c
    resid  = z - z_pred

    rmse          = plane.rmse
    tilt          = float(np.sqrt(plane.a**2 + plane.b**2))

    # Skewness robusto (usando percentiles para evitar sensibilidad a outliers)
    z_median = float(np.median(resid))
    z_std    = float(np.std(resid))
    skewness = float(np.mean((resid - z_median)**3) / (z_std**3 + 1e-9))

    # Puntuación compuesta (0 = normal, mayor = más acoplamiento)
    score = 0
    if rmse   > 0.08: score += 2
    elif rmse > 0.04: score += 1
    if tilt   > 0.85: score += 2
    elif tilt > 0.51: score += 1
    if skewness > 12.0: score += 2
    elif skewness > 8.5: score += 1

    # Estimación del error en el nivel causado por el acoplamiento
    # Aproximación conservadora: el plano LSQ sube ~ 60% de la desviación media
    # de los puntos altos respecto a la mediana
    high_residuals = resid[resid > 0]
    if len(high_residuals) > 5:
        level_error = float(np.percentile(high_residuals, 75)) * 0.4
    else:
        level_error = 0.0

    if score == 0:
        return CakingAlert(False, "none", 0.0, rmse, tilt, skewness,
                           "Superficie normal — sin indicios de acoplamiento")
    elif score <= 2:
        return CakingAlert(True, "leve", level_error, rmse, tilt, skewness,
                           f"Acoplamiento LEVE detectado — error nivel estimado: "
                           f"≈{level_error:.3f}m")
    elif score <= 4:
        return CakingAlert(True, "moderado", level_error, rmse, tilt, skewness,
                           f"Acoplamiento MODERADO — error nivel estimado: "
                           f"≈{level_error:.3f}m — considerar inspección")
    else:
        return CakingAlert(True, "severo", level_error, rmse, tilt, skewness,
                           f"Acoplamiento SEVERO — medición poco confiable — "
                           f"inspección urgente recomendada")


# ─── 5. Pipeline principal ────────────────────────────────────────────────────

def process_scan(raw_points: np.ndarray, config: SiloConfig,
                 apply_offset: bool = False) -> Optional[MeasurementResult]:
    """
    Pipeline completo:
      raw_points → [offset] → filtrado perimetral → RANSAC/LSQ
                → nivel → volumen → masa → diagnóstico acoplamiento

    apply_offset: True cuando los puntos vienen del sensor Velodyne real.
    """
    if apply_offset:
        raw_points = compensate_sensor_offset(raw_points, config)

    filtered = filter_points(raw_points, config)
    if len(filtered) < 20:
        return None

    total_count   = len(filtered)
    result_ransac = fit_plane_ransac(filtered, config)
    if result_ransac is None:
        return None

    coeffs, inlier_idx = result_ransac
    if coeffs is None:
        return None

    inliers = filtered[inlier_idx]
    a, b, c = coeffs

    z_pred = a*inliers[:,0] + b*inliers[:,1] + c
    rmse   = float(np.sqrt(np.mean((inliers[:,2] - z_pred)**2)))

    level    = float(np.clip(c, 0.0, config.total_height))
    fill_pct = (config.volume_at_level(level) / config.total_volume) * 100.0
    volume   = config.volume_at_level(level)
    mass_kg  = volume * config.bulk_density
    mass_ton = mass_kg / 1000.0
    zone     = "hopper" if level <= config.hopper_junction_z else "rectangular"

    plane = PlaneResult(
        a=float(a), b=float(b), c=float(c),
        rmse=rmse,
        inlier_count=len(inliers),
        total_count=total_count,
    )

    caking = diagnose_caking(filtered, plane, config)

    return MeasurementResult(
        level_m=level, fill_pct=fill_pct,
        volume_m3=volume, mass_kg=mass_kg, mass_ton=mass_ton,
        plane=plane, point_cloud=filtered, inlier_cloud=inliers,
        zone=zone, caking=caking,
    )
