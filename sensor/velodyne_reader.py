"""
sensor/velodyne_reader.py
--------------------------
Lector UDP para Velodyne VLP-16.

Configuración del sensor instalado:
    IP sensor:        192.168.3.201
    Máscara:          255.255.255.0
    DATA port:        2368  (nube de puntos)
    Telemetry port:   8308  (estado, temperatura, GPS — opcional)
    Motor RPM:        600   → 10 rot/s → ~754 paquetes/s
    Return type:      Strongest (1 retorno por disparo)
    Phase lock:       OFF
    FOV:              0° – 359° (completo)

Protocolo UDP VLP-16 (Velodyne manual Rev D, sección 9.3):
    Cada paquete = 1206 bytes
        [0   : 1200]  12 bloques de disparo × 100 bytes
        [1200: 1204]  timestamp en microsegundos (uint32 LE)
        [1204]        return mode: 0x37=Strongest, 0x38=Last, 0x39=Dual
        [1205]        sensor type: 0x22 = VLP-16

    Cada bloque (100 bytes):
        [0:2]   flag 0xFFEE  (cabecera de bloque válido)
        [2:4]   ángulo azimutal en centésimas de grado (uint16 LE)
        [4:100] 32 bytes = 16 canales × 2 bytes distancia + 1 byte reflectividad

    Distancia: valor uint16 × 0.002 m  (resolución 2mm)
    Reflectividad: 0-255 (no se usa para nivel, disponible si se necesita)

Ángulos de elevación VLP-16 (fijos, grabados en el sensor):
    Canal  0: -15°    Canal  8:  -7°
    Canal  1:  +1°    Canal  9:  +9°
    Canal  2: -13°    Canal 10:  -5°
    Canal  3:  +3°    Canal 11: +11°
    Canal  4: -11°    Canal 12:  -3°
    Canal  5:  +5°    Canal 13: +13°
    Canal  6:  -9°    Canal 14:  -1°
    Canal  7:  +7°    Canal 15: +15°

Sistema de coordenadas de salida:
    Origen:  centro del fondo de la tolva (Z = 0)
    X, Y:    horizontal (metros)
    Z:       vertical hacia arriba (metros)
    La transformación sensor→silo se aplica en processor.py
    cuando se llama process_scan(..., apply_offset=True)
"""

import math
import socket
import struct
import threading
import time
import numpy as np
from typing import Optional, Callable


# ─── Constantes del protocolo VLP-16 ─────────────────────────────────────────

PACKET_SIZE      = 1206    # bytes exactos por paquete UDP
BLOCKS_PER_PKT   = 12      # bloques de disparo por paquete
CHANNELS_PER_BLK = 16      # láseres del VLP-16
BLOCK_HEADER     = 0xFFEE  # cabecera de bloque válido
# Nota: algunos firmwares envían los bytes invertidos (0xEEFF en little-endian)
# Se acepta ambos valores en el parser (flag)
DIST_RESOLUTION  = 0.002   # metros por unidad (2 mm)
RETURN_STRONGEST = 0x37    # byte de modo de retorno
SENSOR_VLP16     = 0x22    # byte de identificación del modelo

# Ángulos de elevación del VLP-16 en grados (orden de disparo del sensor)
ELEVATION_DEG = [
    -15.0,  1.0, -13.0,  3.0, -11.0,  5.0,  -9.0,  7.0,
     -7.0,  9.0,  -5.0, 11.0,  -3.0, 13.0,  -1.0, 15.0,
]
ELEVATION_RAD = [math.radians(e) for e in ELEVATION_DEG]

# Con 600 RPM y return=Strongest:
#   10 rot/s × ~75.4 paquetes/rot = ~754 paquetes/s
#   Usamos 75 paquetes por scan = exactamente 1 rotación completa ≈ 100ms
PACKETS_PER_SCAN = 75


class VelodyneReader:
    """
    Receptor UDP para Velodyne VLP-16 con return mode Strongest.

    Uso básico:
        reader = VelodyneReader()
        reader.start(callback=mi_funcion)   # mi_funcion(points: np.ndarray)
        ...
        reader.stop()

    Uso síncrono (para calibración):
        reader = VelodyneReader()
        points = reader.get_scan()          # bloquea hasta completar 1 scan
    """

    def __init__(self,
                 host: str  = "192.168.3.4",
                 port: int  = 2368,
                 timeout: float = 3.0):
        """
        host    : IP local donde escuchar.
                  Usar la IP específica del PC (192.168.3.4) cuando el sensor
                  envía a esa IP concreta — necesario en Windows.
                  Si el sensor envía a broadcast (255.255.255.255), usar "0.0.0.0".
        port    : Puerto UDP de datos (2368 por defecto Velodyne)
        timeout : Segundos de espera máxima sin recibir paquetes
        """
        self.host    = host
        self.port    = port
        self.timeout = timeout

        self._sock:   Optional[socket.socket]   = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._lock    = threading.Lock()
        self._latest: Optional[np.ndarray] = None
        self._callback: Optional[Callable] = None

        # Estadísticas de recepción (útiles para diagnóstico)
        self.stats = {
            "packets_received": 0,
            "packets_invalid":  0,
            "scans_completed":  0,
            "points_last_scan": 0,
            "last_packet_ts":   None,
        }

    # ── Ciclo de vida ─────────────────────────────────────────────────────────

    def start(self, callback: Optional[Callable] = None):
        """
        Inicia la escucha UDP en un hilo de fondo.
        Si el socket ya fue abierto previamente (ej: desde main.py antes de
        uvicorn), lo reutiliza en lugar de abrir uno nuevo.
        """
        self._callback = callback
        self._running  = True
        # Reutilizar socket pre-abierto si existe, o abrir uno nuevo
        if self._sock is None:
            self._sock = self._open_socket()
        else:
            print(f"[VLP-16] Reutilizando socket pre-abierto en *:{self.port}")
        self._thread = threading.Thread(
            target=self._listen_loop, daemon=True, name="velodyne-rx")
        self._thread.start()
        print(f"[VLP-16] Listener UDP iniciado en *:{self.port} "
              f"(timeout={self.timeout}s)")

    def stop(self):
        """Detiene el listener y cierra el socket."""
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
        print("[VLP-16] Detenido")

    def get_scan(self, n_packets: int = PACKETS_PER_SCAN) -> Optional[np.ndarray]:
        """
        Modo síncrono: recoge n_packets y devuelve la nube de puntos.
        Bloquea hasta completar el scan o agotar el timeout.
        Útil para calibración y tests.
        """
        sock = self._open_socket()
        all_pts = []
        count   = 0

        try:
            while count < n_packets:
                try:
                    raw, _ = sock.recvfrom(PACKET_SIZE + 42)
                    pts    = self._parse_packet(raw[-PACKET_SIZE:])
                    if pts is not None:
                        all_pts.append(pts)
                        count += 1
                except socket.timeout:
                    print(f"[VLP-16] Timeout esperando paquetes — "
                          f"verificar IP {self.host} y conexión Ethernet")
                    break
        finally:
            sock.close()

        if not all_pts:
            return None
        return np.vstack(all_pts).astype(np.float32)

    @property
    def latest_points(self) -> Optional[np.ndarray]:
        with self._lock:
            return self._latest

    # ── Loop de recepción UDP ─────────────────────────────────────────────────

    def _open_socket(self) -> socket.socket:
        """
        Abre el socket UDP replicando exactamente el método que funciona
        en Windows con el VLP-16 enviando a IP específica:

            $udp = New-Object System.Net.Sockets.UdpClient
            $udp.Client.SetSocketOption('Socket','ReuseAddress',$true)
            $udp.Client.Bind(IPEndPoint(IPAddress.Any, 2368))

        La clave en Windows es:
          1. Crear el socket SIN bind implícito
          2. Setear SO_REUSEADDR ANTES del bind
          3. Hacer bind en IPAddress.Any (0.0.0.0) — no en la IP específica
          4. Setear timeout DESPUÉS del bind
        """
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Paso crítico en Windows: SO_REUSEADDR ANTES del bind
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        # Bind en 0.0.0.0 (IPAddress.Any) — mismo que el test PowerShell
        sock.bind(("", self.port))
        # Timeout DESPUÉS del bind
        sock.settimeout(self.timeout)
        print(f"[VLP-16] Socket UDP enlazado en 0.0.0.0:{self.port}")
        return sock

    def _listen_loop(self):
        """Hilo de fondo: recibe paquetes y entrega scans completos."""
        buffer = []
        timeout_count = 0
        print(f"[VLP-16] _listen_loop iniciado — socket fd={self._sock.fileno()} "
              f"running={self._running}")

        while self._running:
            try:
                raw, addr = self._sock.recvfrom(PACKET_SIZE + 42)
                timeout_count = 0  # reset contador de timeouts
                self.stats["packets_received"] += 1
                self.stats["last_packet_ts"]    = time.time()

                # Log del primer paquete recibido
                if self.stats["packets_received"] == 1:
                    print(f"[VLP-16] ✓ PRIMER PAQUETE recibido de {addr[0]}:{addr[1]} "
                          f"({len(raw)} bytes)")

                pts = self._parse_packet(raw[-PACKET_SIZE:])
                if pts is not None:
                    buffer.append(pts)
                else:
                    self.stats["packets_invalid"] += 1

                if len(buffer) >= PACKETS_PER_SCAN:
                    scan = np.vstack(buffer).astype(np.float32)
                    buffer = []
                    self.stats["scans_completed"]  += 1
                    self.stats["points_last_scan"]  = len(scan)
                    print(f"[VLP-16] ✓ Scan #{self.stats['scans_completed']} completo — "
                          f"{len(scan)} puntos")
                    with self._lock:
                        self._latest = scan
                    if self._callback:
                        try:
                            self._callback(scan)
                        except Exception as e:
                            print(f"[VLP-16] Error en callback: {e}")
                elif self.stats["packets_received"] % 10 == 0:
                    print(f"[VLP-16] Buffer: {len(buffer)}/{PACKETS_PER_SCAN} paquetes")

            except socket.timeout:
                timeout_count += 1
                if timeout_count <= 3:
                    print(f"[VLP-16] Timeout #{timeout_count} — "
                          f"socket fd={self._sock.fileno()} "
                          f"running={self._running} "
                          f"pkts_recibidos={self.stats['packets_received']}")
                if self.stats["packets_received"] == 0 and timeout_count % 5 == 1:
                    print("[VLP-16] Sin datos — verificar:")
                    print(f"         · IP sensor: 192.168.3.201")
                    print(f"         · Destination IP del sensor apunta a este PC")
                    print(f"         · Firewall Windows permite python.exe UDP 2368")
                continue

            except OSError as e:
                print(f"[VLP-16] OSError en _listen_loop: {e}")
                break

        print(f"[VLP-16] _listen_loop terminado — "
              f"pkts={self.stats['packets_received']} "
              f"scans={self.stats['scans_completed']}")

    # ── Parser del paquete UDP VLP-16 ─────────────────────────────────────────

    def _parse_packet(self, data: bytes) -> Optional[np.ndarray]:
        """
        Decodifica un paquete UDP de 1206 bytes del VLP-16.

        Retorna array [N, 3] con puntos [X, Y, Z] en metros,
        en el sistema de coordenadas del SENSOR (origen en el sensor).
        La transformación al sistema del silo se hace en processor.py.

        Convención de ejes del sensor montado mirando hacia abajo:
            X: apunta en la dirección del "cero azimutal" del sensor
            Y: 90° en sentido antihorario desde X
            Z: hacia ABAJO desde el sensor (distancia vertical al producto)

        En processor.py, compensate_sensor_offset() convierte a:
            Z_silo = sensor_height - Z_sensor   (invierte Z)
            X_silo = X_sensor + sensor_x_offset
            Y_silo = Y_sensor + sensor_y_offset
        """
        if len(data) < PACKET_SIZE:
            return None

        # Diagnóstico del primer paquete — mostrar valores reales del sensor
        if not hasattr(self, '_pkt_diagnosed'):
            self._pkt_diagnosed = True
            sensor_type  = data[1205]
            return_mode  = data[1204]
            flag0 = struct.unpack_from('<H', data, 0)[0]
            flag1 = struct.unpack_from('<H', data, 100)[0]
            flag2 = struct.unpack_from('<H', data, 200)[0]
            dist0 = struct.unpack_from('<H', data, 4)[0] * DIST_RESOLUTION
            print(f"[VLP-16] Diagnóstico paquete:")
            print(f"         sensor_type = 0x{sensor_type:02X} "
                  f"(esperado 0x22=VLP-16)")
            print(f"         return_mode = 0x{return_mode:02X} "
                  f"(esperado 0x37=Strongest)")
            print(f"         flag bloque 0 = 0x{flag0:04X} "
                  f"(esperado 0xFFEE)")
            print(f"         flag bloque 1 = 0x{flag1:04X}")
            print(f"         flag bloque 2 = 0x{flag2:04X}")
            print(f"         distancia ch0 = {dist0:.3f}m")
            # Mostrar Z calculado para cada canal con azimuth=0
            print(f"[VLP-16] Z calculado por canal (sensor base abajo, azimuth=0):")
            for ch, el_deg in enumerate(ELEVATION_DEG):
                el = math.radians(el_deg)
                # Con base abajo: Z positivo = hacia abajo
                z_dir = "↓ hacia producto" if el_deg < 0 else "↑ hacia techo"
                print(f"         Canal {ch:2d} el={el_deg:+5.1f}° → "
                      f"Z={-math.sin(el):+.4f} {z_dir}")

        points = []

        for blk in range(BLOCKS_PER_PKT):
            offset = blk * 100
            flag = struct.unpack_from('<H', data, offset)[0]
            # Aceptar 0xFFEE (big-endian) y 0xEEFF (little-endian, este sensor)
            if flag not in (0xFFEE, 0xEEFF):
                continue

            # Ángulo azimutal en centésimas de grado → radianes
            azimuth_raw = struct.unpack_from('<H', data, offset + 2)[0]
            azimuth_deg = azimuth_raw / 100.0
            azimuth_rad = math.radians(azimuth_deg)

            # Interpolación azimutal entre bloques consecutivos
            # (el sensor gira mientras dispara, cada bloque toma ~55.3µs)
            # Para mayor precisión se podría interpolar, pero con 600 RPM
            # el error es <0.2° por bloque → despreciable para nivel de silo
            az = azimuth_rad

            for ch in range(CHANNELS_PER_BLK):
                ch_offset = offset + 4 + ch * 3

                # Distancia: 2 bytes uint16 LE × 0.002 m
                dist_raw   = struct.unpack_from('<H', data, ch_offset)[0]
                distance_m = dist_raw * DIST_RESOLUTION

                # Filtrar puntos inválidos (distancia = 0 → sin retorno)
                if distance_m < 0.01:
                    continue

                # reflectivity = data[ch_offset + 2]  # disponible si se necesita

                el = ELEVATION_RAD[ch]

                # Conversión esférica → cartesiana
                # Sensor montado BASE ABAJO (posición normal de diseño):
                #   Ángulos negativos (-15° a -1°) apuntan hacia ABAJO → láseres útiles
                #   Ángulos positivos (+1° a +15°) apuntan hacia ARRIBA → al techo
                #
                # Z en sistema del sensor: positivo = hacia abajo (hacia el producto)
                #   sin(el negativo) < 0 → invertimos signo → Z positivo hacia abajo
                #
                # En processor.py: Z_silo = sensor_z - Z_sensor
                r_xy = distance_m * math.cos(el)
                x    = r_xy * math.sin(az)
                y    = r_xy * math.cos(az)
                z    = -distance_m * math.sin(el)  # negativo: Z+ apunta hacia abajo

                points.append([x, y, z])

        if not points:
            return None

        return np.array(points, dtype=np.float32)

    # ── Telemetría opcional (puerto 8308) ─────────────────────────────────────

    def get_telemetry(self, telemetry_port: int = 8308) -> Optional[dict]:
        """
        Lee un paquete de telemetría del VLP-16 (puerto 8308).
        Retorna temperatura, voltaje, RPM real, etc.
        Útil para diagnóstico, no necesario para la medición de nivel.
        """
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(2.0)
        try:
            sock.bind((self.host, telemetry_port))
            data, _ = sock.recvfrom(512)
            if len(data) < 512:
                return None
            # Paquete de telemetría VLP-16: 512 bytes
            # Bytes 198-199: temperatura del sensor (°C × 100)
            # Bytes 200-201: voltaje de entrada (mV)
            temp_raw    = struct.unpack_from('<H', data, 198)[0]
            voltage_raw = struct.unpack_from('<H', data, 200)[0]
            return {
                "temperature_c": temp_raw / 100.0,
                "voltage_mv":    voltage_raw,
                "raw_length":    len(data),
            }
        except socket.timeout:
            return None
        finally:
            sock.close()

    def print_stats(self):
        """Imprime estadísticas de recepción para diagnóstico."""
        s = self.stats
        print(f"[VLP-16] Estadísticas:")
        print(f"  Paquetes recibidos: {s['packets_received']}")
        print(f"  Paquetes inválidos: {s['packets_invalid']}")
        print(f"  Scans completados:  {s['scans_completed']}")
        print(f"  Puntos último scan: {s['points_last_scan']}")
        if s['last_packet_ts']:
            ago = time.time() - s['last_packet_ts']
            print(f"  Último paquete:     hace {ago:.1f}s")
