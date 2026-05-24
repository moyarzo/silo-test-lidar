"""
calibrate.py
-------------
Script de calibración con silo vacío.

CÓMO USAR:
  1. Asegurarse de que el silo esté COMPLETAMENTE VACÍO
  2. Conectar el sensor Velodyne a la red
  3. Verificar que el PC y el sensor están en la misma subred
  4. Ejecutar:

     python calibrate.py

  5. El script recolecta 10 scans (~15 segundos), analiza la geometría
     y guarda los resultados en calibration.json
  6. La próxima vez que corras main.py, cargará calibration.json
     automáticamente

OPCIONES:
  --lidar-ip   192.168.3.201   IP del sensor (default Velodyne de fábrica)
  --lidar-port 2368            Puerto UDP (default Velodyne)
  --scans      10              Número de scans a recolectar
  --density    750             Densidad del producto en kg/m³

NOTA: Si el silo no está vacío, la calibración será incorrecta.
      Los resultados son válidos mientras el sensor no se mueva físicamente.
      Si se reinstala el sensor, repetir la calibración.
"""

import argparse
import sys
from pathlib import Path

# Agregar el directorio raíz al path para importar módulos del proyecto
sys.path.insert(0, str(Path(__file__).parent))

from core.silo_config import SiloConfig
from core.calibration import calibrate_empty_silo, save_calibration, \
                              load_calibration, print_calibration_report
from sensor.velodyne_reader import VelodyneReader


def main():
    parser = argparse.ArgumentParser(
        description="Calibración del sistema LiDAR con silo vacío",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__
    )
    parser.add_argument("--lidar-ip",   default="192.168.3.201",
                        help="IP del sensor Velodyne (default: 192.168.3.201)")
    parser.add_argument("--lidar-port", type=int, default=2368,
                        help="Puerto UDP del sensor (default: 2368)")
    parser.add_argument("--pc-ip",      default="192.168.3.4",
                        help="IP del PC en la red del sensor (default: 192.168.3.4)")
    parser.add_argument("--scans",      type=int, default=10,
                        help="Número de scans a recolectar (default: 10)")
    parser.add_argument("--density",    type=float, default=750.0,
                        help="Densidad del producto en kg/m³ (default: 750)")
    parser.add_argument("--show",       action="store_true",
                        help="Mostrar calibración guardada sin recalibrar")
    args = parser.parse_args()

    # ── Solo mostrar calibración existente ────────────────────────────────────
    if args.show:
        cal = load_calibration()
        if cal is None:
            print("No existe calibration.json — ejecuta sin --show para calibrar")
        else:
            print_calibration_report(cal)
        return

    # ── Calibración completa ──────────────────────────────────────────────────
    config = SiloConfig(bulk_density=args.density)

    print(f"\n{'='*55}")
    print(f"  SISTEMA LiDAR SILO — CALIBRACIÓN")
    print(f"{'='*55}")
    print(f"  Sensor:  {args.lidar_ip}:{args.lidar_port}")
    print(f"  PC IP:   {args.pc_ip} (recepción UDP)")
    print(f"  Scans:   {args.scans}")
    print(f"  Densidad:{args.density} kg/m³")
    print(f"\n  ⚠  VERIFICAR QUE EL SILO ESTÁ COMPLETAMENTE VACÍO")
    print(f"  ⚠  NO agregar ni retirar producto durante la calibración")

    respuesta = input("\n  ¿El silo está vacío y listo para calibrar? [s/N]: ").strip().lower()
    if respuesta not in ("s", "si", "sí", "y", "yes"):
        print("  Calibración cancelada.")
        return

    # Conectar sensor
    print(f"\n  Conectando — escuchando UDP en {args.pc_ip}:{args.lidar_port}...")
    sensor = VelodyneReader(host=args.pc_ip, port=args.lidar_port)

    try:
        # Ejecutar calibración
        result = calibrate_empty_silo(sensor, config, n_scans=args.scans)

        # Guardar
        save_calibration(result)

        print("  ✓ Calibración completada exitosamente")
        print(f"  ✓ Resultados guardados en calibration.json")
        print(f"\n  Próximo paso: ejecutar  python main.py --real")

    except RuntimeError as e:
        print(f"\n  ✗ Error durante la calibración: {e}")
        print(f"\n  Verifique:")
        print(f"    - IP del sensor: {args.lidar_ip}")
        print(f"    - Cable Ethernet conectado")
        print(f"    - PC en la misma subred (ej: 192.168.3.100)")
        print(f"    - El sensor está encendido (LED verde)")
        sys.exit(1)

    finally:
        sensor.stop()


if __name__ == "__main__":
    main()
