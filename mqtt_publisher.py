"""
mqtt_publisher.py
-----------------
Publicador MQTT para enviar mediciones del silo a un broker remoto.

Instalar dependencia:
    pip install paho-mqtt

Uso desde main.py (se activa con --mqtt):
    python main.py --real --mqtt --mqtt-broker 34.XX.XX.XX --mqtt-silo silo1

Topics publicados:
    silos/{silo_id}/medicion     → JSON con nivel, volumen, masa, % llenado
    silos/{silo_id}/status       → estado de conexión del sensor
    silos/{silo_id}/puntos       → nube de puntos reducida (opcional, --mqtt-puntos)

Formato del mensaje en silos/{silo_id}/medicion:
{
    "ts":         "2026-05-22 10:30:00",
    "silo_id":    "silo1",
    "nivel_m":    5.234,
    "fill_pct":   65.4,
    "volume_m3":  52.71,
    "mass_ton":   39.53,
    "zone":       "rectangular",
    "rmse":       0.031,
    "sensor_ok":  true
}
"""

import json
import time
import threading
import numpy as np
from typing import Optional

try:
    import paho.mqtt.client as mqtt
    MQTT_AVAILABLE = True
except ImportError:
    MQTT_AVAILABLE = False


class MQTTPublisher:
    """
    Publica mediciones del silo a un broker MQTT.
    Compatible con cualquier broker: Mosquitto, HiveMQ, EMQX, AWS IoT, etc.
    """

    def __init__(self,
                 broker_host:    str   = "localhost",
                 broker_port:    int   = 1883,
                 silo_id:        str   = "silo1",
                 publish_points: bool  = False,
                 username:       Optional[str] = None,
                 password:       Optional[str] = None,
                 use_tls:        bool  = False):
        """
        broker_host    : IP o hostname del broker MQTT (VM Google Cloud)
        broker_port    : Puerto del broker (1883 sin TLS, 8883 con TLS)
        silo_id        : Identificador único del silo (ej: "silo1", "silo_norte")
        publish_points : Si True, también publica la nube de puntos reducida
        username       : Usuario MQTT (si el broker requiere autenticación)
        password       : Contraseña MQTT
        use_tls        : Si True, usa conexión cifrada SSL/TLS
        """
        if not MQTT_AVAILABLE:
            raise ImportError(
                "paho-mqtt no está instalado.\n"
                "Ejecutar: pip install paho-mqtt"
            )

        self.broker_host    = broker_host
        self.broker_port    = broker_port
        self.silo_id        = silo_id
        self.publish_points = publish_points

        # Topics
        self.topic_medicion = f"silos/{silo_id}/medicion"
        self.topic_status   = f"silos/{silo_id}/status"
        self.topic_puntos   = f"silos/{silo_id}/puntos"

        # Estado
        self._connected  = False
        self._lock       = threading.Lock()
        self._pub_count  = 0

        # Cliente MQTT
        self._client = mqtt.Client(
            client_id=f"silo_lidar_{silo_id}",
            clean_session=True,
        )

        if username:
            self._client.username_pw_set(username, password)

        if use_tls:
            self._client.tls_set()

        # Callbacks
        self._client.on_connect    = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_publish    = self._on_publish

    # ── Ciclo de vida ─────────────────────────────────────────────────────────

    def start(self):
        """Conectar al broker y empezar el loop en segundo plano."""
        print(f"[MQTT] Conectando a {self.broker_host}:{self.broker_port} "
              f"(silo_id={self.silo_id})")
        try:
            self._client.connect(self.broker_host, self.broker_port, keepalive=60)
            self._client.loop_start()  # hilo de fondo para red
        except Exception as e:
            print(f"[MQTT] Error al conectar: {e}")
            print(f"[MQTT] Verificar que el broker esté activo en {self.broker_host}")

    def stop(self):
        """Publicar estado offline y desconectar limpiamente."""
        self._publish_status(online=False)
        self._client.loop_stop()
        self._client.disconnect()
        print("[MQTT] Desconectado")

    @property
    def connected(self) -> bool:
        return self._connected

    # ── Publicar medición ─────────────────────────────────────────────────────

    def publish_measurement(self, result, config) -> bool:
        """
        Publica una medición en el topic silos/{silo_id}/medicion.

        result : MeasurementResult del procesador
        config : SiloConfig del silo

        Retorna True si se publicó correctamente.
        """
        if not self._connected:
            return False

        payload = {
            "ts":        time.strftime("%Y-%m-%d %H:%M:%S"),
            "silo_id":   self.silo_id,
            "nivel_m":   round(float(result.level_m),   3),
            "fill_pct":  round(float(result.fill_pct),  1),
            "volume_m3": round(float(result.volume_m3), 2),
            "mass_ton":  round(float(result.mass_ton),  2),
            "mass_kg":   round(float(result.mass_kg),   0),
            "zone":      result.zone,
            "rmse":      round(float(result.plane.rmse), 4),
            "inliers":   int(result.plane.inlier_count),
            "sensor_ok": True,
            "config": {
                "total_height":  config.total_height,
                "total_volume":  round(config.total_volume, 2),
                "bulk_density":  config.bulk_density,
            }
        }

        try:
            info = self._client.publish(
                self.topic_medicion,
                json.dumps(payload),
                qos=1,        # QoS 1: entrega garantizada al menos una vez
                retain=True,  # el broker guarda el último valor
            )
            with self._lock:
                self._pub_count += 1

            if self._pub_count % 10 == 1:
                print(f"[MQTT] #{self._pub_count} publicado → {self.topic_medicion} "
                      f"nivel={result.level_m:.3f}m fill={result.fill_pct:.1f}%")
            return True

        except Exception as e:
            print(f"[MQTT] Error al publicar: {e}")
            return False

    def publish_points(self, points: np.ndarray, max_pts: int = 500):
        """
        Publica nube de puntos reducida (opcional).
        Útil si el dashboard quiere mostrar el visualizador 3D.
        """
        if not self._connected or not self.publish_points:
            return

        if len(points) > max_pts:
            idx    = np.random.choice(len(points), max_pts, replace=False)
            points = points[idx]

        payload = {
            "ts":     time.strftime("%Y-%m-%d %H:%M:%S"),
            "silo_id": self.silo_id,
            "n_pts":  len(points),
            "pts":    points.flatten().astype(float).tolist(),
        }

        try:
            self._client.publish(
                self.topic_puntos,
                json.dumps(payload),
                qos=0,        # QoS 0 para datos grandes — mejor esfuerzo
                retain=False,
            )
        except Exception as e:
            print(f"[MQTT] Error publicando puntos: {e}")

    # ── Status online/offline ─────────────────────────────────────────────────

    def _publish_status(self, online: bool):
        payload = json.dumps({
            "ts":       time.strftime("%Y-%m-%d %H:%M:%S"),
            "silo_id":  self.silo_id,
            "online":   online,
        })
        try:
            self._client.publish(self.topic_status, payload, qos=1, retain=True)
        except Exception:
            pass

    # ── Callbacks MQTT ────────────────────────────────────────────────────────

    def _on_connect(self, client, userdata, flags, rc):
        codes = {
            0: "Conectado OK",
            1: "Versión de protocolo incorrecta",
            2: "Client ID inválido",
            3: "Broker no disponible",
            4: "Usuario/contraseña incorrectos",
            5: "No autorizado",
        }
        if rc == 0:
            self._connected = True
            self._publish_status(online=True)
            print(f"[MQTT] ✓ Conectado al broker {self.broker_host}:{self.broker_port}")
            print(f"[MQTT]   Publicando en: {self.topic_medicion}")
        else:
            self._connected = False
            print(f"[MQTT] ✗ Error de conexión: {codes.get(rc, f'código {rc}')}")

    def _on_disconnect(self, client, userdata, rc):
        self._connected = False
        if rc != 0:
            print(f"[MQTT] Desconexión inesperada (rc={rc}) — reconectando...")

    def _on_publish(self, client, userdata, mid):
        pass  # confirmación de publicación — silencioso
