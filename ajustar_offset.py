"""
ajustar_offset.py
-----------------
Ajusta el z_offset sin necesidad de vaciar el silo.

Uso cuando tienes una medición manual de referencia:
    python ajustar_offset.py --nivel-real 6.16 --nivel-medido 6.13

O interactivo:
    python ajustar_offset.py
"""
import sys, json, argparse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from core.silo_config import SiloConfig
from core.calibration import load_calibration, save_calibration

def main():
    parser = argparse.ArgumentParser(description="Ajustar z_offset desde medición conocida")
    parser.add_argument("--nivel-real",    type=float, default=None,
                        help="Nivel real medido manualmente (metros desde el fondo)")
    parser.add_argument("--nivel-medido",  type=float, default=None,
                        help="Nivel que muestra el sistema actualmente (metros)")
    parser.add_argument("--pct-real",      type=float, default=None,
                        help="Porcentaje real de llenado (alternativa a --nivel-real)")
    parser.add_argument("--historial",     action="store_true",
                        help="Mostrar historial de ajustes anteriores")
    args = parser.parse_args()

    config = SiloConfig()
    cal    = load_calibration() or {}

    # Mostrar historial si se pide
    if args.historial:
        historial = cal.get('historial_ajustes', [])
        print(f"\n{'='*60}")
        print(f"  HISTORIAL DE AJUSTES DE CALIBRACIÓN")
        print(f"  z_offset actual: {cal.get('z_offset', 0.0):+.5f} m")
        print(f"{'='*60}")
        if not historial:
            print("  Sin ajustes registrados aún.")
        else:
            for i, h in enumerate(historial, 1):
                print(f"\n  Ajuste #{i} — {h['fecha']}")
                print(f"    Nivel real:    {h['nivel_real_m']:.4f} m")
                print(f"    Nivel medido:  {h['nivel_medido_m']:.4f} m")
                print(f"    Corrección:    {h['correccion_m']:+.5f} m")
                print(f"    z_offset:      {h['z_offset_antes']:+.5f} → {h['z_offset_nuevo']:+.5f} m")
        print(f"\n{'='*60}\n")
        return

    config = SiloConfig()
    cal    = load_calibration() or {}

    print(f"\n{'='*55}")
    print(f"  AJUSTE DE Z_OFFSET")
    print(f"{'='*55}")
    print(f"  z_offset actual: {cal.get('z_offset', 0.0):+.4f} m")
    print(f"  sensor_z actual: {config.sensor_z:.4f} m")

    # Obtener nivel real
    nivel_real = args.nivel_real
    if nivel_real is None and args.pct_real is not None:
        # Convertir porcentaje a nivel
        target_vol = args.pct_real / 100.0 * config.total_volume
        lo, hi = 0.0, config.total_height
        for _ in range(60):
            mid = (lo + hi) / 2
            if config.volume_at_level(mid) < target_vol:
                lo = mid
            else:
                hi = mid
        nivel_real = (lo + hi) / 2
        print(f"  {args.pct_real}% → nivel real = {nivel_real:.4f}m")

    # Modo interactivo si no se pasaron argumentos
    if nivel_real is None:
        print(f"\n  Opciones:")
        print(f"  1. Ingresar nivel real en metros (medición con huincha)")
        print(f"  2. Ingresar porcentaje real de llenado")
        opcion = input("\n  ¿Ingresar (1) nivel en metros o (2) porcentaje? [1/2]: ").strip()

        if opcion == "2":
            pct = float(input("  Porcentaje real de llenado (ej: 94.0): "))
            target_vol = pct / 100.0 * config.total_volume
            lo, hi = 0.0, config.total_height
            for _ in range(60):
                mid = (lo + hi) / 2
                if config.volume_at_level(mid) < target_vol:
                    lo = mid
                else:
                    hi = mid
            nivel_real = (lo + hi) / 2
            print(f"  {pct}% → nivel real = {nivel_real:.4f}m")
        else:
            nivel_real = float(input("  Nivel real en metros desde el fondo de la tolva: "))

    nivel_medido = args.nivel_medido
    if nivel_medido is None:
        nivel_medido = float(input(f"  Nivel que muestra el sistema actualmente (metros): "))

    # Calcular corrección
    # El sistema mide: nivel_medido = real_level - z_offset_error
    # Para corregir: nuevo_z_offset = z_offset_actual + (nivel_real - nivel_medido)
    correccion   = nivel_real - nivel_medido
    z_offset_nuevo = cal.get('z_offset', 0.0) + correccion

    vol_real    = config.volume_at_level(nivel_real)
    vol_medido  = config.volume_at_level(nivel_medido)
    pct_real    = vol_real   / config.total_volume * 100
    pct_medido  = vol_medido / config.total_volume * 100
    masa_real   = vol_real   * config.bulk_density / 1000

    print(f"\n  {'─'*45}")
    print(f"  Nivel real:    {nivel_real:.4f}m  ({pct_real:.1f}%)")
    print(f"  Nivel medido:  {nivel_medido:.4f}m  ({pct_medido:.1f}%)")
    print(f"  Corrección:    {correccion:+.4f}m")
    print(f"  z_offset:      {cal.get('z_offset',0):+.4f}m → {z_offset_nuevo:+.4f}m")
    print(f"  Masa calculada con nivel real: {masa_real:.2f} toneladas")
    print(f"  {'─'*45}")

    confirmar = input("\n  ¿Guardar corrección en calibration.json? [s/N]: ").strip().lower()
    if confirmar not in ("s", "si", "sí", "y", "yes"):
        print("  Cancelado — no se guardó ningún cambio")
        return

    # Guardar con historial acumulativo
    import time as _time
    entrada_historial = {
        "fecha":          _time.strftime("%Y-%m-%d %H:%M:%S"),
        "nivel_real_m":   round(nivel_real, 4),
        "nivel_medido_m": round(nivel_medido, 4),
        "correccion_m":   round(correccion, 5),
        "z_offset_antes": round(cal.get('z_offset', 0.0), 5),
        "z_offset_nuevo": round(z_offset_nuevo, 5),
    }

    cal['z_offset']   = round(z_offset_nuevo, 5)
    cal['timestamp']  = _time.strftime("%Y-%m-%d %H:%M:%S")
    cal['notes']      = (f"Último ajuste: nivel_real={nivel_real:.4f}m "
                         f"corrección={correccion:+.4f}m")
    if 'bulk_density' not in cal:
        cal['bulk_density'] = config.bulk_density

    # Agregar al historial (lista acumulativa)
    if 'historial_ajustes' not in cal:
        cal['historial_ajustes'] = []
    cal['historial_ajustes'].append(entrada_historial)

    save_calibration(cal)
    print(f"\n  ✓ z_offset guardado: {z_offset_nuevo:+.4f}m")
    print(f"  ✓ Ajustes acumulados: {len(cal['historial_ajustes'])}")
    print(f"  ✓ Reiniciar el servidor para aplicar: python main.py --real")

if __name__ == "__main__":
    main()
