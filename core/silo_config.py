"""
core/silo_config.py
--------------------
Configuración física del silo industrial.

Geometría fija (medida en obra):
  ┌─────────────────────────────┐  ← Z = 6.73m  techo (sensor aquí)
  │                             │
  │   Cuerpo rectangular        │  5.95m alto
  │   3.48 × 3.48 m             │
  │                             │
  └──────────┬──────────┬───────┘  ← Z = 0.78m  unión tolva/cuerpo
             │  Tolva   │
             │ 3.48×3.48│  0.78m alto
             │  →2.78×2.78        │
             └────┬─────┘  ← Z = 0.00m  fondo tolva (referencia nivel)
                  │ descarga

Coordenadas del sistema:
  Origen (0,0,0) : centro del fondo de la tolva
  X, Y           : horizontal (X = ancho, Y = profundidad)
  Z              : vertical hacia arriba

Sensor:
  Montado en el techo, desplazado al borde de una pared lateral.
  Posición medida en obra:
    sensor_x = 0.0m   (centrado en X)
    sensor_y = +1.22m (1.22m desde el centro, 1.75m de la pared más cercana)
    Distancia techo → ventana óptica del sensor = 0.22m
    sensor_z = 6.73 - 0.22 = 6.51m desde el fondo de la tolva
  Ajustable con calibración.
"""

from dataclasses import dataclass, field
import math


@dataclass
class SiloConfig:

    # ── Geometría del cuerpo rectangular ─────────────────────────────────────
    rect_width:  float = 3.48   # metros — lado del cuadrado (sección cuadrada)
    rect_height: float = 5.95   # metros — altura del cuerpo rectangular

    # ── Geometría de la tolva troncopiramidal ─────────────────────────────────
    hopper_height:      float = 0.78   # metros — altura de la tolva
    hopper_base_top:    float = 3.48   # metros — lado de la base superior (= rect_width)
    hopper_base_bottom: float = 2.78   # metros — lado de la base inferior (descarga)

    # ── Producto a granel ─────────────────────────────────────────────────────
    bulk_density: float = 750.0   # kg/m³ — ajustar según producto
                                   # Trigo:   730-830 kg/m³
                                   # Maíz:    700-750 kg/m³
                                   # Soja:    700-760 kg/m³
                                   # Cebada:  580-650 kg/m³

    # ── Posición del sensor en el techo ──────────────────────────────────────
    # Coordenadas relativas al centro del silo en planta.
    # Montaje actual: sensor inclinado 45° cerca de la pared oeste.
    sensor_x: float = -1.19  # metros — 55cm de la pared oeste (-1.74 + 0.55)
    sensor_y: float = 0.0    # metros — centrado norte-sur

    # Distancia desde el techo hasta la ventana óptica del sensor (medida en obra)
    # sensor_z = total_height - ceiling_offset + z_offset (calibración)
    ceiling_offset: float = 0.28  # metros — 28cm del techo a la ventana óptica

    # ── Inclinación del sensor (montaje a 45°) ─────────────────────────────────
    # El sensor está volcado para barrer la superficie del producto.
    # tilt_deg: ángulo de inclinación respecto a la VERTICAL (eje del sensor)
    #   0°  = sensor mirando recto hacia abajo (eje vertical)
    #   45° = sensor volcado 45° (barre en abanico desde una pared a la otra)
    #   90° = sensor horizontal
    # tilt_axis: eje del silo alrededor del cual se inclina
    #   'y' = vuelca en el plano X-Z (barre de pared oeste a este)  ← actual
    #   'x' = vuelca en el plano Y-Z (barre de pared sur a norte)
    # tilt_dir: dirección del vuelco (+1 o -1) — se ajusta con /api/raw
    tilt_deg:  float = 45.0   # grados de inclinación desde la vertical
    tilt_axis: str   = 'y'    # eje de rotación del vuelco
    tilt_dir:  float = 1.0    # dirección: +1 vuelca hacia +X, -1 hacia -X

    # Margen de exclusión bajo el sensor (descarta rebotes del techo)
    # Todo punto con Z > (sensor_z - ceiling_exclusion) se descarta como techo.
    # Con sensor a 6.45m y exclusión de 1.0m, se descartan puntos sobre 5.45m.
    ceiling_exclusion: float = 1.0  # metros bajo el sensor a excluir

    # ── Offsets de calibración ────────────────────────────────────────────────
    # Cargados automáticamente desde calibration.json
    z_offset:           float = 0.0   # metros — corrección de altura del sensor
    azimuth_offset_deg: float = 0.0   # grados — corrección de rotación azimutal
    tilt_a:             float = 0.0   # inclinación residual del sensor en X
    tilt_b:             float = 0.0   # inclinación residual del sensor en Y

    # ── Parámetros de procesamiento ───────────────────────────────────────────
    min_range:         float = 0.3    # metros — distancia mínima válida del sensor
    max_range:         float = 50.0   # metros — distancia máxima válida
    ransac_threshold:  float = 0.05   # metros — tolerancia RANSAC para inliers
    ransac_iterations: int   = 120    # iteraciones RANSAC
    grid_resolution:   int   = 40     # celdas por lado para integración de volumen

    # ─────────────────────────────────────────────────────────────────────────
    # Propiedades calculadas
    # ─────────────────────────────────────────────────────────────────────────

    @property
    def total_height(self) -> float:
        """Altura total del silo desde el fondo de la tolva hasta el techo."""
        return self.hopper_height + self.rect_height        # 6.73m

    @property
    def sensor_z(self) -> float:
        """Altura Z del sensor desde el fondo de la tolva.
        = altura total del silo - distancia techo a ventana óptica + offset de calibración
        = 6.73 - 0.22 + z_offset = 6.51 + z_offset
        """
        return self.total_height - self.ceiling_offset + self.z_offset

    @property
    def hopper_junction_z(self) -> float:
        """Altura Z de la unión tolva / cuerpo rectangular."""
        return self.hopper_height                           # 0.78m

    @property
    def rect_half(self) -> float:
        return self.rect_width / 2.0                        # 1.74m

    @property
    def hopper_top_half(self) -> float:
        return self.hopper_base_top / 2.0                   # 1.74m

    @property
    def hopper_bottom_half(self) -> float:
        return self.hopper_base_bottom / 2.0                # 1.39m

    @property
    def volume_hopper_full(self) -> float:
        """Volumen total de la tolva troncopiramidal (m³).
        Fórmula exacta: V = h/3 * (A1 + A2 + sqrt(A1*A2))
        """
        A1 = self.hopper_base_top    ** 2     # 3.48² = 12.11 m²
        A2 = self.hopper_base_bottom ** 2     # 2.78² =  7.73 m²
        return (self.hopper_height / 3.0) * (A1 + A2 + math.sqrt(A1 * A2))

    @property
    def volume_rect_full(self) -> float:
        """Volumen total del cuerpo rectangular (m³)."""
        return self.rect_width ** 2 * self.rect_height

    @property
    def total_volume(self) -> float:
        """Volumen total del silo (m³)."""
        return self.volume_hopper_full + self.volume_rect_full

    def volume_at_level(self, level_m: float) -> float:
        """
        Volumen de producto para un nivel dado (m³).

        level_m: altura desde el fondo de la tolva (Z=0).

        Tramo tolva  (0 ≤ level ≤ hopper_height):
          Integración analítica del tronco de pirámide truncado.

        Tramo rectangular (level > hopper_height):
          Volumen tolva completa + rect_width² × (level - hopper_height)
        """
        level_m = float(max(0.0, min(self.total_height, level_m)))

        if level_m <= self.hopper_height:
            b = self.hopper_base_bottom
            t = self.hopper_base_top
            h = self.hopper_height
            z = level_m
            if abs(t - b) < 1e-9:
                return b ** 2 * z
            coeff   = h / (3.0 * (t - b))
            top_val = (b + (t - b) * z / h) ** 3
            bot_val = b ** 3
            return coeff * (top_val - bot_val)
        else:
            rect_fill = self.rect_width ** 2 * (level_m - self.hopper_height)
            return self.volume_hopper_full + rect_fill

    def describe(self) -> str:
        """Resumen legible de la configuración."""
        lines = [
            "Configuración del silo:",
            f"  Cuerpo rect:   {self.rect_width} × {self.rect_width} × {self.rect_height} m",
            f"  Tolva:         {self.hopper_base_top}×{self.hopper_base_top} "
            f"→ {self.hopper_base_bottom}×{self.hopper_base_bottom}, h={self.hopper_height}m",
            f"  Altura total:  {self.total_height:.2f} m",
            f"  Volumen total: {self.total_volume:.2f} m³",
            f"  Densidad:      {self.bulk_density} kg/m³",
            f"  Sensor XYZ:    ({self.sensor_x:.3f}, {self.sensor_y:.3f}, {self.sensor_z:.3f}) m",
            f"  Dist. techo:   {self.ceiling_offset:.3f} m (techo → ventana óptica)",
            f"  Inclinación:   {self.tilt_deg:.1f}° eje '{self.tilt_axis}' dir {self.tilt_dir:+.0f}",
            f"  Z offset cal:  {self.z_offset:+.4f} m",
            f"  Azimuth cal:   {self.azimuth_offset_deg:+.2f}°",
        ]
        return "\n".join(lines)
