# Contribuir al proyecto del reactor

## Informar de un problema

Abre un issue con un título específico. Indica el sistema operativo, versión de Python, versión del programa y si el problema ocurre con el PLC desconectado. Describe los pasos, el resultado esperado y el observado. Para problemas de comunicación añade una sola línea de telemetría anonimizada y la variante de placa.

Evita incluir bases de datos completas, rutas personales, credenciales o capturas con información de terceros. Si el fallo afecta al control físico, documenta lo que ya observaste sin repetir una maniobra de riesgo.

## Proponer un cambio

1. Haz un fork y crea una rama para un solo cambio.
2. Ejecuta `python -m unittest -v test_reactor` desde la raíz con Python 3.12. Las pruebas usan bases temporales y no abren el puerto serie.
3. Añade una prueba que reproduzca el problema. Para cambios en cálculos, indica las unidades y el resultado esperado.
4. Si modificas el protocolo, verifica que HMI y PLC interpreten las mismas señales. Distingue las pruebas con datos grabados de las realizadas en banco.
5. Envía un pull request con el motivo, los archivos afectados y la salida de las pruebas. Explica qué quedó sin validar.

## Tareas para empezar

- Añadir pruebas de importación de CSV con coma decimal y sesiones múltiples.
- Verificar el tratamiento de líneas de telemetría incompletas.
- Documentar la versión de Simulink y los bloques requeridos tras abrir el modelo en un entorno compatible.
