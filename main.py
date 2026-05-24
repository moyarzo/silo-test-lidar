"""
Sistema de medición de silo con LiDAR Velodyne
===============================================

MODOS DE USO:

  Simulación (sin sensor):
    python main.py
    python main.py --fill 75        # silo al 75% de llenado inicial

  Sensor real (requiere calibración previa):
    python calibrate.py             # PRIMERO calibrar con silo vacío
    python main.py --real           # luego correr en modo real

  Opciones adicionales:
    --host      0.0.0.0             Host del servidor web
    --port      8000                Puerto del servidor web
    --lidar-ip  192.168.3.201       IP del sensor Velodyne
    --lidar-port 2368               Puerto UDP del sensor
    --density   750                 Densidad del granel en kg/m³

URLS disponibles al correr:
    http://localhost:8000           Dashboard con datos en tiempo real
    http://localhost:8000/3d        Visualizador 3D interactivo
    http://localhost:8000/api/scan  Última medición en JSON
"""

import argparse
import sys
import os
import uvicorn
from pathlib import Path

# Cargar .env si existe (sin dependencia de python-dotenv)
_env_file = Path(__file__).parent / ".env"
if _env_file.exists():
    for line in _env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

sys.path.insert(0, str(Path(__file__).parent))

from api.server import create_app
from sensor.simulator import SimulatedVelodyne
from sensor.velodyne_reader import VelodyneReader
from core.silo_config import SiloConfig
from core.calibration import apply_calibration, load_calibration, \
                              print_calibration_report


def main():
    parser = argparse.ArgumentParser(
        description="Sistema LiDAR Silo Monitor",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__
    )
    parser.add_argument("--real",         action="store_true")
    parser.add_argument("--host",         default=os.getenv("HOST",         "0.0.0.0"))
    parser.add_argument("--port",         type=int, default=int(os.getenv("PORT", "8000")))
    parser.add_argument("--lidar-ip",     default=os.getenv("LIDAR_IP",     "192.168.3.201"))
    parser.add_argument("--pc-ip",        default=os.getenv("PC_IP",        "0.0.0.0"))
    parser.add_argument("--density",      type=float, default=float(os.getenv("BULK_DENSITY","750")))
    parser.add_argument("--fill",         type=float, default=60.0)
    parser.add_argument("--mqtt",         action="store_true",
                        default=bool(os.getenv("MQTT_BROKER","")))
    parser.add_argument("--mqtt-broker",  default=os.getenv("MQTT_BROKER",  "localhost"))
    parser.add_argument("--mqtt-port",    type=int, default=int(os.getenv("MQTT_PORT","1883")))
    parser.add_argument("--mqtt-silo",    default=os.getenv("MQTT_SILO_ID", "silo1"))
    parser.add_argument("--mqtt-user",    default=os.getenv("MQTT_USER",    None))
    parser.add_argument("--mqtt-password",default=os.getenv("MQTT_PASSWORD",None))
    parser.add_argument("--mqtt-tls",     action="store_true")
    args = parser.parse_args()

    # ── Configuración base del silo (geometría fija medida en obra) ───────────
    config = SiloConfig(
        rect_width          = 3.48,
        rect_height         = 5.95,
        hopper_height       = 0.78,
        hopper_base_top     = 3.48,
        hopper_base_bottom  = 2.78,
        bulk_density        = 750.0,
        # ── Montaje a 45° cerca de la pared oeste ──────────────────────────
        sensor_x            = -1.19,   # 55cm de la pared oeste (-1.74 + 0.55)
        sensor_y            = 0.0,     # centrado norte-sur
        ceiling_offset      = 0.28,    # 28cm del techo a la ventana óptica
        tilt_deg            = 30.0,    # ángulo real medido en obra (antes 45°)
        tilt_axis           = 'y',     # vuelca en plano X-Z (oeste→este)
        tilt_dir            = 1.0,     # dirección del vuelco
        ceiling_exclusion   = 0.25,    # 0.25m * cos(30°) = 0.22m → corte en ~6.23m
    )

    # ── Cargar calibración si existe ──────────────────────────────────────────
    config = apply_calibration(config)

    # Sobreescribir densidad si se pasa por argumento
    if args.density is not None:
        config.bulk_density = args.density

    # ── Mostrar resumen de configuración ──────────────────────────────────────
    print(f"\n{'='*55}")
    print(f"  SISTEMA LiDAR SILO MONITOR")
    print(f"{'='*55}")
    print(config.describe())

    # ── Modo real vs simulación ───────────────────────────────────────────────
    if args.real:
        cal = load_calibration()
        if cal is None:
            print("\n  ⚠  ADVERTENCIA: No existe calibration.json")
            print("  ⚠  Las mediciones pueden ser inexactas.")
            print("  ⚠  Ejecutar 'python calibrate.py' con el silo vacío")
            print("       para calibrar el sistema antes de operar.\n")
            resp = input("  ¿Continuar de todas formas? [s/N]: ").strip().lower()
            if resp not in ("s", "si", "sí", "y", "yes"):
                print("  Abortado. Ejecuta primero: python calibrate.py")
                sys.exit(0)
        else:
            print_calibration_report(cal)

        print(f"\n[LiDAR] Modo REAL · sensor en {args.lidar_ip} · escuchando en puerto 2368")
        sensor = VelodyneReader(host="", port=2368)
        # Abrir el socket UDP en el hilo principal ANTES de uvicorn
        # Esto evita problemas de firewall que bloquean hilos secundarios en Windows
        try:
            sensor._sock = sensor._open_socket()
            print(f"[LiDAR] Socket UDP abierto correctamente en *:2368")
        except Exception as e:
            print(f"[LiDAR] ERROR abriendo socket: {e}")
            sys.exit(1)

    else:
        print(f"\n[LiDAR] Modo SIMULACIÓN · llenado inicial = {args.fill:.0f}%")
        sensor = SimulatedVelodyne(config=config)
        sensor.set_fill_pct(args.fill)

    # ── Lanzar servidor web ───────────────────────────────────────────────────
    app = create_app(sensor=sensor, config=config, real_mode=args.real)

    # ── MQTT publisher (opcional) ─────────────────────────────────────────────
    mqtt_pub = None
    if args.mqtt:
        try:
            from mqtt_publisher import MQTTPublisher
            mqtt_pub = MQTTPublisher(
                broker_host = args.mqtt_broker,
                broker_port = args.mqtt_port,
                silo_id     = args.mqtt_silo,
                username    = args.mqtt_user,
                password    = args.mqtt_password,
                use_tls     = args.mqtt_tls,
            )
            mqtt_pub.start()
            # Inyectar el publisher en la app para que server.py lo use
            app.state.mqtt_pub = mqtt_pub
            print(f"[MQTT]  Broker: {args.mqtt_broker}:{args.mqtt_port}")
            print(f"[MQTT]  Topic:  silos/{args.mqtt_silo}/medicion")
        except ImportError:
            print("[MQTT]  ⚠ paho-mqtt no instalado — ejecutar: pip install paho-mqtt")
        except Exception as e:
            print(f"[MQTT]  ⚠ Error iniciando MQTT: {e}")

    print(f"\n[Web]   Dashboard:     http://localhost:{args.port}")
    print(f"[Web]   Visualizador:  http://localhost:{args.port}/3d")
    print(f"[Web]   API JSON:      http://localhost:{args.port}/api/scan")
    print(f"[Web]   Diagnóstico:   http://localhost:{args.port}/api/raw")
    print(f"\n  Ctrl+C para detener\n")

    try:
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            log_level="warning",
        )
    except KeyboardInterrupt:
        print("\n[Server] Detenido por el usuario")
    finally:
        sensor.stop()
        if mqtt_pub:
            mqtt_pub.stop()
        print("[Server] Sensor detenido. Hasta luego.")


if __name__ == "__main__":
    main()
