"""Resumen del ensayo de referencia. Solo usa la biblioteca estándar."""
import csv
import math
from pathlib import Path
from statistics import fmean


def leer(ruta):
    with Path(ruta).open(encoding="utf-8-sig", newline="") as archivo:
        datos = []
        for fila in csv.DictReader(archivo):
            punto = {k: float(fila[k]) for k in
                     ("tiempo_s", "AT_ppm", "SP_AT_ppm", "TT1_C", "TT2_C", "FCV_pct")}
            if not all(math.isfinite(v) for v in punto.values()):
                raise ValueError("La serie contiene valores no finitos")
            if datos and punto["tiempo_s"] <= datos[-1]["tiempo_s"]:
                raise ValueError("Los tiempos deben ser crecientes")
            datos.append(punto)
    if not datos:
        raise ValueError("Faltan muestras")
    return datos


def resumen(datos):
    errores = [p["SP_AT_ppm"] - p["AT_ppm"] for p in datos]
    return {
        "Muestras": len(datos),
        "Duración (s)": datos[-1]["tiempo_s"] - datos[0]["tiempo_s"],
        "AT inicial (ppm)": datos[0]["AT_ppm"],
        "AT final (ppm)": datos[-1]["AT_ppm"],
        "Error final (ppm)": errores[-1],
        "Error absoluto medio (ppm)": fmean(map(abs, errores)),
        "FCV media (%)": fmean(p["FCV_pct"] for p in datos),
    }


if __name__ == "__main__":
    for nombre, valor in resumen(leer(Path(__file__).with_name("ensayo_600.csv"))).items():
        print(f"{nombre}: {round(valor, 3)}")
