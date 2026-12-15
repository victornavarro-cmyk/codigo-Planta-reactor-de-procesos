"""Archivo SQLite de las practicas del reactor."""
import csv
import sqlite3
from pathlib import Path

SENSORES = ("TT2_C", "TT1_C", "AT_ppm")
CAMPOS = ("fecha_local", "tiempo_s", "modo", *SENSORES, "FCV_pct",
          "SP_TT2_C", "SP_TT1_C", "SP_AT_ppm", "SV2", "PP1", "PP2", "fuente", "fase")
CALIDAD = tuple("estado_" + k for k in SENSORES)
HISTORICOS = ("control.csv", "IDENTIFICACION_REACTOR2026.csv")


class Archivo:
    def __init__(self, carpeta):
        carpeta = Path(carpeta)
        carpeta.mkdir(exist_ok=True)
        self.db = sqlite3.connect(carpeta / "reactor.sqlite3", timeout=0.5)
        try:
            self.db.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TABLE IF NOT EXISTS practicas (
                    id INTEGER PRIMARY KEY, origen TEXT NOT NULL, sesion_original INTEGER,
                    inicio TEXT NOT NULL, UNIQUE(origen,sesion_original));
                CREATE TABLE IF NOT EXISTS muestras (
                    id INTEGER PRIMARY KEY, practica_id INTEGER NOT NULL REFERENCES practicas(id),
                    fecha_local TEXT NOT NULL, tiempo_s REAL, modo TEXT,
                    TT2_C REAL, TT1_C REAL, AT_ppm REAL, FCV_pct REAL,
                    SP_TT2_C REAL, SP_TT1_C REAL, SP_AT_ppm REAL,
                    SV2 INTEGER, PP1 INTEGER, PP2 INTEGER, fuente TEXT, fase TEXT,
                    estado_TT2_C TEXT, estado_TT1_C TEXT, estado_AT_ppm TEXT);
                CREATE INDEX IF NOT EXISTS por_practica ON muestras(practica_id,id);
                CREATE TABLE IF NOT EXISTS referencias (
                    modo TEXT, sensor TEXT, minimo REAL, maximo REAL, cantidad INTEGER,
                    PRIMARY KEY(modo,sensor));
            """)
            with self.db:
                for nombre in HISTORICOS:
                    ruta = carpeta / nombre
                    if ruta.exists() and not self.db.execute(
                            "SELECT 1 FROM practicas WHERE origen=?", (nombre,)).fetchone():
                        self.importar(ruta)
            # Los ensayos describen lo observado. Los avisos usan los limites de operacion.
            with self.db:
                self.db.execute("""CREATE TABLE IF NOT EXISTS limites_operacion (
                    modo TEXT, sensor TEXT, minimo REAL NOT NULL, maximo REAL NOT NULL,
                    PRIMARY KEY(modo,sensor), CHECK(minimo <= maximo))""")
                for modo, min_tt2, min_tt1 in (("Manual", 28.07, 26.92),
                                               ("Automático", 27.01, 26.46)):
                    self.db.executemany("INSERT OR IGNORE INTO limites_operacion VALUES(?,?,?,?)",
                                        [(modo, "TT2_C", min_tt2, 57.16),
                                         (modo, "TT1_C", min_tt1, 53.33),
                                         (modo, "AT_ppm", 300., 800.)])
                self.db.execute("""UPDATE limites_operacion SET minimo=300
                                   WHERE sensor='AT_ppm' AND minimo=380""")
            self.rangos = {(m, s): (lo, hi) for m, s, lo, hi in self.db.execute(
                "SELECT modo,sensor,minimo,maximo FROM limites_operacion")}
        except Exception:
            self.db.close()
            raise

    def importar(self, ruta):
        sesiones = {}
        with ruta.open(encoding="utf-8-sig", newline="") as archivo:
            lector = csv.reader(archivo, delimiter=";")
            encabezados = next(lector)
            if len(encabezados) != 19 or encabezados[12:15] != ["SV2", "PP1", "PP2"]:
                raise ValueError(f"Formato incompatible en {ruta.name}")
            for fila in lector:
                if not fila:
                    continue
                fecha, modo, sesion = fila[0], fila[17], int(fila[15])
                if sesion not in sesiones:
                    sesiones[sesion] = self.db.execute(
                        "INSERT INTO practicas(origen,sesion_original,inicio) VALUES(?,?,?)",
                        (ruta.name, sesion, fecha)).lastrowid
                def valor(i):
                    return float(fila[i].replace(",", ".")) if fila[i] else None
                datos = (fecha, valor(1), modo, *(valor(i) for i in (2,3,4,11,5,6,7,12,13,14)),
                         fila[16], fila[18])
                self.insertar(sesiones[sesion], datos, ("historico",) * 3)
        for sensor in SENSORES:
            self.db.execute(f"""INSERT OR REPLACE INTO referencias
                SELECT modo, ?, MIN({sensor}), MAX({sensor}), COUNT({sensor})
                FROM muestras JOIN practicas ON practica_id=practicas.id
                WHERE sesion_original IS NOT NULL GROUP BY modo""", (sensor,))

    def insertar(self, practica, datos, calidad):
        campos = ("practica_id", *CAMPOS, *CALIDAD)
        self.db.execute(f"INSERT INTO muestras({','.join(campos)}) VALUES({','.join('?' for _ in campos)})",
                        (practica, *datos, *calidad))

    def clasificar(self, modo, datos):
        estados = []
        for sensor in SENSORES:
            rango = self.rangos.get((modo, sensor))
            if rango is None:
                estados.append("sin referencia")
            elif rango[0] <= datos[sensor] <= rango[1]:
                estados.append("en rango")
            else:
                estados.append("fuera de rango")
        return estados

    def guardar(self, practica, fila, estados):
        with self.db:
            if practica is None:
                practica = self.db.execute("INSERT INTO practicas(origen,inicio) VALUES('USB',?)",
                                           (fila["fecha_local"],)).lastrowid
            self.insertar(practica, (fila.get(k) for k in CAMPOS), estados)
        return practica
