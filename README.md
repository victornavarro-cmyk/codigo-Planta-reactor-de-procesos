# Código de la planta de reactor de procesos

**Universidad del Cauca · Ingeniería en Automatización Industrial**

Este proyecto reúne la interfaz de supervisión (HMI), el programa del PLC M-Duino y el modelo de Simulink para estudiar la respuesta de un reactor. Permite comparar el modo manual con el control en cascada y registrar las variables de cada ensayo.

[Analizar datos](#reproducir-el-ensayo) · [Instrumentación](#instrumentación-y-comunicación) · [Contribuir](CONTRIBUTING.md) · [Licencia MIT](LICENSE)

## Reproducir el ensayo

**¿Alcanzó el reactor los 600 ppm?** En este tramo, la concentración subió de 410,41 a 460,12 ppm. La lectura más alta fue de 460,65 ppm. Al terminar faltaban **139,88 ppm** para llegar a la consigna.

![Concentración por debajo de la consigna y apertura de la válvula durante 21 minutos](respuesta.svg)

Con Python 3.12 puedes reproducir las métricas y ejecutar las pruebas sin PLC, sin abrir la HMI y sin instalar dependencias externas. Descarga el ZIP, extráelo y abre una terminal en la carpeta del proyecto.

```powershell
py -3.12 analisis.py
py -3.12 -m unittest -v test_reactor
```

| Métrica | Resultado |
| --- | ---: |
| Muestras | 1 286 |
| Duración | 1 285,063 s |
| Error absoluto medio de concentración | 150,483 ppm |
| Apertura media de la FCV | 18,99 % |

[Datos del ensayo](ensayo_600.csv) · [Cálculo de métricas](analisis.py) · [Pruebas](test_reactor.py)

El CSV contiene el primer tramo automático continuo a 600 ppm del registro de control del 4 de diciembre de 2026. El tiempo empieza en cero y se excluyen la muestra manual inicial y los cambios de consigna posteriores. Cada fila conserva el tiempo relativo, la concentración, su consigna, ambas temperaturas y la apertura. Se usan coma como separador de columnas y punto decimal.

El error final es la consigna menos la última medición. El error absoluto medio promedia las diferencias absolutas por muestra. El tramo no permite determinar el tiempo de establecimiento en 600 ppm ni identificar por sí solo la causa del error. Las ganancias de este ensayo no se verificaron contra las actuales del PLC.

## Arquitectura del sistema

![Esquema de los tres lazos de control del reactor](cascada.png)

## Cómo funciona el control

En modo manual, el operador ajusta la apertura de la válvula de agua caliente. En cascada, introduce la consigna de concentración. Cada controlador calcula la referencia del siguiente lazo hasta determinar la apertura de la válvula.

| Lazo | Variable observada | Salida del controlador |
| --- | --- | --- |
| Externo | Concentración AT (ppm) | Consigna de temperatura del reactor |
| Intermedio | Temperatura del reactor TT1 (°C) | Consigna de temperatura de la chaqueta |
| Interno | Temperatura de la chaqueta TT2 (°C) | Apertura de la válvula FCV (%) |

## Instrumentación y comunicación

| Señal | Canal del M-Duino | Interpretación en el programa |
| --- | --- | --- |
| AT | I0.10 | Concentración en ppm, limitada por software entre 300 y 800 |
| TT1 | I0.12 | Temperatura del reactor en °C |
| TT2 | I0.11 | Temperatura de la chaqueta en °C |
| FCV | A0.5 | Apertura en porcentaje |
| SV2, PP1, PP2 | Q0.1, Q0.2, Q0.3 | Llenado, retorno y recirculación, respectivamente |

El PLC ejecuta el control cada 200 ms y emite telemetría cada segundo. La HMI recibe datos por USB serie a 115200 baudios y guarda las muestras en SQLite.

**Detalle de compatibilidad.** El firmware imprime `AT(TT1)` y conserva un comentario sobre una estimación desde TT1. El cálculo ejecutado usa el voltaje de I0.10 multiplicado por 865,48 menos 140,03. La HMI acepta tanto `AT(TT1)` como `AT(I0.10)`. Los límites de visualización no acreditan una calibración del instrumento.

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

## Contribuciones y licencia

Consulta [cómo reportar problemas y proponer cambios](CONTRIBUTING.md). Las pruebas cubren el análisis de datos y SQLite. La comunicación física, la interfaz gráfica y la ejecución en Simulink requieren validación aparte.

La [licencia MIT](LICENSE) cubre el código propio en Python y Arduino y su documentación de software. Quedan fuera el informe, las imágenes, los datos experimentales, el modelo de Simulink y cualquier material de terceros.
