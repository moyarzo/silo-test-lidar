# Silo LiDAR Monitor

Sistema de medición de nivel, volumen y masa de producto a granel en silos
industriales usando sensor Velodyne VLP-16 y visualización web 3D en tiempo real.

## Arquitectura

```
VLP-16 (montaje 45°, pared oeste)
      ↓ UDP 2368
PC del silo (python main.py --real)
      ↓ MQTT (opcional)
VM Google Cloud → Dashboard web
```

## Estructura del proyecto

```
silo_lidar/
├── main.py                    Servidor principal
├── calibrate.py               Calibración con silo vacío
├── ajustar_offset.py          Ajuste de offset sin vaciar el silo
├── check_sensor.py            Diagnóstico VLP-16
├── mqtt_publisher.py          Publicador MQTT para VM remota
├── silo_3d_visualizer.html    Visualizador 3D interactivo
├── .env.example               Plantilla de configuración
├── requirements.txt
├── core/
│   ├── silo_config.py         Geometría y parámetros del silo
│   ├── processor.py           Filtrado, RANSAC, LSQ, volumen
│   └── calibration.py         Lógica de calibración
├── sensor/
│   ├── velodyne_reader.py     Parser UDP VLP-16
│   └── simulator.py           Simulador para desarrollo
├── api/
│   └── server.py              FastAPI HTTP + WebSocket
└── dashboard/
    └── html_page.py           Dashboard métricas
```

## Instalación

```bash
git clone https://github.com/TU_USUARIO/silo-lidar.git
cd silo-lidar
pip install -r requirements.txt
cp .env.example .env
# Editar .env con los valores de tu instalación
```

## Uso

```bash
# Verificar conexión con el sensor
python check_sensor.py

# Calibrar con silo vacío (primera vez)
python calibrate.py

# Operación normal
python main.py --real

# Con publicación MQTT a VM remota
python main.py --real --mqtt --mqtt-broker IP_VM --mqtt-silo silo1

# Ajustar medición sin vaciar el silo
python ajustar_offset.py
python ajustar_offset.py --historial
```

## URLs del servidor

| URL | Descripción |
|-----|-------------|
| `http://localhost:8000` | Dashboard métricas |
| `http://localhost:8000/3d` | Visualizador 3D |
| `http://localhost:8000/api/scan` | Última medición JSON |
| `http://localhost:8000/api/raw` | Diagnóstico puntos |
| `http://localhost:8000/api/raw_crudo` | Puntos crudos sin transformar |
| `http://localhost:8000/api/registros` | Registros de calibración |
| `http://localhost:8000/api/status` | Estado del sistema |

## Configuración del silo

```
Cuerpo rectangular:    3.48 × 3.48 × 5.95 m
Tolva troncopiramidal: 3.48×3.48 → 2.78×2.78 m, h=0.78m
Altura total:          6.73 m
Volumen total:         ~79.7 m³
```

## Montaje del sensor VLP-16

```
Posición:     X=-1.19m (55cm pared oeste), Y=0 (centrado N-S)
Altura:       Z=6.45m (28cm bajo el techo)
Inclinación:  30° desde la vertical, eje Y (barre de oeste a este)
IP sensor:    192.168.3.201
```

## MQTT Topics

| Topic | Contenido | QoS |
|-------|-----------|-----|
| `silos/{id}/medicion` | nivel, volumen, masa, % | 1 retain |
| `silos/{id}/status` | online/offline | 1 retain |

## Archivos generados localmente (no en git)

- `calibration.json` — offset y correcciones de calibración
- `registros_calibracion.json` — registros para calibración del radar futuro
- `.env` — credenciales y configuración local
