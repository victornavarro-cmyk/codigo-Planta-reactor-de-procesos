# Código de la planta de reactor de procesos

**Universidad del Cauca · Ingeniería en Automatización Industrial**

Este proyecto reúne la interfaz de supervisión (HMI), el programa del PLC M-Duino y el modelo de Simulink para estudiar la respuesta de un reactor. Permite comparar el modo manual con el control en cascada y registrar las variables de cada ensayo.

![Esquema de los tres lazos de control del reactor](cascada.png)

## Cómo funciona el control

En modo manual, el operador ajusta la apertura de la válvula de agua caliente. En cascada, introduce la consigna de concentración. Cada controlador calcula la referencia del siguiente lazo hasta determinar la apertura de la válvula.

| Lazo | Variable observada | Salida del controlador |
| --- | --- | --- |
| Externo | Concentración AT (ppm) | Consigna de temperatura del reactor |
| Intermedio | Temperatura del reactor TT1 (°C) | Consigna de temperatura de la chaqueta |
| Interno | Temperatura de la chaqueta TT2 (°C) | Apertura de la válvula FCV (%) |

## Abrir la HMI en Windows

1. Instala Python 3.12 con Tcl/Tk. Descarga el repositorio desde **Code → Download ZIP** y extrae su contenido.
2. Abre PowerShell en la carpeta que contiene `hmi_reactor.py` y ejecuta los siguientes comandos.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe hmi_reactor.py
```

3. Comprueba que se abra la interfaz y se vea el esquema. Conserva `cascada.png`, `tendencias.py` y `archivo_reactor.py` junto al programa principal.
4. Para comunicarte con el PLC, selecciona su puerto COM y **115200 baudios**. Cierra el monitor serie de Arduino si está usando el mismo puerto.

> Antes de operar la planta física, verifica con el responsable del laboratorio la placa, el cableado, los límites de operación y las protecciones.

## Archivos del proyecto

| Recurso | Función |
| --- | --- |
| [HMI](hmi_reactor.py) | Interfaz, comunicación serie y exportación a CSV. |
| [Tendencias](tendencias.py) | Gráficas de las variables y exportación a PNG. |
| [Registro de prácticas](archivo_reactor.py) | Almacenamiento de muestras y sesiones en SQLite. |
| [Programa del PLC](control.ino) | Control manual y en cascada para Industrial Shields M-Duino 21+ / 21+ GPRS. |
| [Modelo de Simulink](diagrama_2026a.slx) | Modelo para abrir en MATLAB con Simulink. |
| [Diagrama de lazo](Diagrama%20de%20Lazo%20Reactor.png) | Referencia gráfica de la instrumentación. |
| [Informe de resultados](Informe_reactor_esfuerzos_de_control%20%281%29.docx) | Seguimiento de consigna y esfuerzos de control. |

Para abrir el programa del PLC, copia `control.ino` en una carpeta llamada `control` y ábrelo en Arduino IDE con el paquete de placas de Industrial Shields. Selecciona la variante que corresponda al equipo del laboratorio.

## Datos de los ensayos

La HMI crea `Registros/reactor.sqlite3` en la primera ejecución. No necesitas una base previa. Si dispones de los históricos `control.csv` e `IDENTIFICACION_REACTOR2026.csv`, colócalos en `Registros` antes de iniciar la aplicación. La carpeta se excluye de Git para mantener los ensayos locales.

Si aparece `No module named 'serial'`, vuelve a instalar las dependencias con el Python del entorno virtual indicado arriba. El paquete se llama `pyserial`.
