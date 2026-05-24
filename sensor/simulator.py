"""
sensor/simulator.py
--------------------
Simulador de nube de puntos para silo industrial de geometría compleja:
  - Cuerpo rectangular 3.48 × 3.48 × 5.95 m
  - Tolva troncopiramidal 3.48×3.48 → 2.78×2.78, 0.78 m alto

El sensor está montado en el techo, desplazado al borde de una pared:
  Posición: (sensor_x=0.0, sensor_y=+1.22m), Z = 6.73m

Los puntos se generan en coordenadas del SILO (Z=0 en fondo de tolva),
para que el procesador los reciba listos sin necesidad de offset.
En el sensor real, el módulo velodyne_reader.py entregará puntos en
coordenadas del sensor y se aplicará compensate_sensor_offset().
"""

import math
import time
import threading
import numpy as np
from typing import Optional, Callable
from core.silo_config import SiloConfig


class SimulatedVelodyne:
    """
    Simulador de nube de puntos 3D para silo con geometría compleja.
    Misma interfaz que VelodyneReader.
    """

    def __init__(self, config: SiloConfig, scan_interval: float = 1.5,
                 n_points: int = 1500):
        self.config        = config
        self.scan_interval = scan_interval
        self.n_points      = n_points

        self._running  = False
        self._thread: Optional[threading.Thread] = None
        self._callback: Optional[Callable]       = None
        self._latest_points: Optional[np.ndarray] = None
        self._lock = threading.Lock()

        # Nivel inicial: 60% del volumen total
        # Invertir volume_at_level para obtener el nivel correspondiente
        self._sim_level = self._level_for_fill(0.60)
        self._seed      = float(np.random.randint(0, 10000))

    # ── Interfaz pública ──────────────────────────────────────────────────────

    def start(self, callback: Optional[Callable] = None):
        self._callback = callback
        self._running  = True
        self._thread   = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        print(f"[Simulator] Nivel inicial = {self._sim_level:.2f}m "
              f"({self._fill_pct():.1f}% del volumen total = {self.config.total_volume:.1f}m³)")

    def stop(self):
        self._running = False

    def get_scan(self) -> np.ndarray:
        return self._generate_scan()

    def set_level(self, level_m: float):
        self._sim_level = float(
            np.clip(level_m, 0.05, self.config.total_height - 0.05))
        self._seed = float(np.random.randint(0, 10000))

    def set_fill_pct(self, pct: float):
        """Ajustar nivel por porcentaje de llenado (0-100)."""
        self.set_level(self._level_for_fill(pct / 100.0))

    @property
    def latest_points(self) -> Optional[np.ndarray]:
        with self._lock:
            return self._latest_points

    # ── Loop de fondo ─────────────────────────────────────────────────────────

    def _loop(self):
        while self._running:
            scan = self._generate_scan()
            with self._lock:
                self._latest_points = scan
            if self._callback and scan is not None:
                self._callback(scan)
            time.sleep(self.scan_interval)

    # ── Utilidades de volumen ─────────────────────────────────────────────────

    def _fill_pct(self) -> float:
        v = self.config.volume_at_level(self._sim_level)
        return v / self.config.total_volume * 100.0

    def _level_for_fill(self, frac: float) -> float:
        """Bisección para invertir volume_at_level(level) = frac * total_volume."""
        target = frac * self.config.total_volume
        lo, hi = 0.0, self.config.total_height
        for _ in range(60):
            mid = (lo + hi) / 2.0
            if self.config.volume_at_level(mid) < target:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2.0

    # ── Modelo de superficie ──────────────────────────────────────────────────

    def _surface_z(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """
        Altura Z de la superficie del producto en cada punto (x, y).
        Coordenadas relativas al CENTRO del silo.
        """
        W  = self.config.rect_width    # 3.48m
        H  = self.config.total_height
        lv = self._sim_level
        s  = self._seed

        # Normalizar al rango [-1, 1] sobre la base cuadrada
        nx = x / (W / 2.0)
        ny = y / (W / 2.0)

        amp1 = H * 0.025
        amp2 = H * 0.012
        amp3 = H * 0.006

        surf = (lv
                + amp1 * np.sin(nx * 2.9 + s * 0.7) * np.cos(ny * 2.1 + s * 1.2)
                + amp2 * np.sin(nx * 5.3 + ny * 4.7 + s * 0.5)
                + amp3 * np.cos(nx * 9.1 - ny * 7.8 + s * 1.7))

        # Cono suave: producto se acumula en el centro al llenar
        r_norm = np.sqrt(nx**2 + ny**2)
        surf  -= H * 0.018 * r_norm**2

        return np.clip(surf, 0.02, H - 0.02)

    # ── Generación de la nube ─────────────────────────────────────────────────

    def _generate_scan(self) -> np.ndarray:
        """
        Genera puntos sobre la superficie del producto respetando la geometría
        real del silo: zona rectangular o zona de tolva según el nivel.

        Los puntos se distribuyen en la sección horizontal disponible a la
        altura del nivel del producto.
        """
        config = self.config
        H_total = config.total_height
        H_junc  = config.hopper_junction_z   # 0.78m
        lv      = self._sim_level
        rng     = np.random.default_rng()
        N       = self.n_points

        # Determinar la sección horizontal donde cae la superficie del producto
        if lv >= H_junc:
            # Superficie en zona rectangular — sección cuadrada 3.48×3.48
            half = config.rect_half   # 1.74m
            x_pts = rng.uniform(-half, half, N)
            y_pts = rng.uniform(-half, half, N)
        else:
            # Superficie en zona de tolva — sección cuadrada que varía con Z
            side = (config.hopper_base_bottom
                    + (config.hopper_base_top - config.hopper_base_bottom)
                    * lv / config.hopper_height)
            half = side / 2.0
            x_pts = rng.uniform(-half, half, N)
            y_pts = rng.uniform(-half, half, N)

        # Altura de la superficie (con rugosidad del producto)
        z_surf = self._surface_z(x_pts, y_pts)

        # Ruido de medición del LiDAR (~5mm σ)
        z_pts = np.clip(z_surf + rng.normal(0, 0.005, N), 0.0, H_total)

        pts = np.column_stack([x_pts, y_pts, z_pts]).astype(np.float32)

        # ── Outliers realistas (~2%) ───────────────────────────────────────────
        n_out = max(3, N // 50)

        # Reflexiones especulares (Z sobre la superficie)
        n_refl = n_out // 2
        half_r = config.rect_half
        x_r = rng.uniform(-half_r, half_r, n_refl)
        y_r = rng.uniform(-half_r, half_r, n_refl)
        z_r = rng.uniform(lv + 0.2, H_total, n_refl)
        refl = np.column_stack([x_r, y_r,
                                np.clip(z_r, 0, H_total)]).astype(np.float32)

        # Puntos en las paredes del cuerpo rectangular
        n_wall = n_out - n_refl
        side_w = rng.choice(4, n_wall)   # 0=norte, 1=sur, 2=este, 3=oeste
        z_w    = rng.uniform(H_junc, H_total, n_wall)
        x_w    = np.where(side_w == 2,  half_r,
                 np.where(side_w == 3, -half_r,
                 rng.uniform(-half_r, half_r, n_wall)))
        y_w    = np.where(side_w == 0,  half_r,
                 np.where(side_w == 1, -half_r,
                 rng.uniform(-half_r, half_r, n_wall)))
        walls  = np.column_stack([x_w, y_w, z_w]).astype(np.float32)

        return np.vstack([pts, refl, walls])
