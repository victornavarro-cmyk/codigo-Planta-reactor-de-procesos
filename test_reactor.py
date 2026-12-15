"""Pruebas sin PLC, interfaz gráfica ni escritura en Registros."""
import tempfile
import unittest
from pathlib import Path

from analisis import leer, resumen
from archivo_reactor import Archivo


class Datos(unittest.TestCase):
    def test_ensayo(self):
        puntos = leer(Path(__file__).with_name("ensayo_600.csv"))
        self.assertEqual(len(puntos), 1286)
        self.assertTrue(all(p["SP_AT_ppm"] == 600 for p in puntos))
        self.assertAlmostEqual(resumen(puntos)["Error final (ppm)"], 139.88)
        self.assertTrue(all(0 <= p["FCV_pct"] <= 100 for p in puntos))

    def test_error_absoluto(self):
        puntos = [{"tiempo_s": t, "AT_ppm": v, "SP_AT_ppm": 10, "FCV_pct": 20}
                  for t, v in enumerate([8, 14])]
        self.assertEqual(resumen(puntos)["Error absoluto medio (ppm)"], 3)

    def test_tiempos_repetidos(self):
        with tempfile.TemporaryDirectory() as carpeta:
            ruta = Path(carpeta) / "datos.csv"
            ruta.write_text("tiempo_s,AT_ppm,SP_AT_ppm,TT1_C,TT2_C,FCV_pct\n"
                            + "0,400,600,30,31,40\n" * 2, encoding="utf8")
            with self.assertRaisesRegex(ValueError, "crecientes"):
                leer(ruta)


class Registro(unittest.TestCase):
    def setUp(self):
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.archivo = Archivo(carpeta.name)
        self.addCleanup(self.archivo.db.close)
        self.fila = dict(TT2_C=33, TT1_C=30, AT_ppm=500, modo="Manual",
                         fecha_local="2026-01-01T00:00:00", tiempo_s=0)

    def test_limites_inclusivos(self):
        for valor in (300, 800, 299, 801):
            with self.subTest(valor=valor):
                self.fila["AT_ppm"] = valor
                estado = self.archivo.clasificar("Manual", self.fila)
                esperado = "en rango" if 300 <= valor <= 800 else "fuera de rango"
                self.assertEqual(estado, ["en rango", "en rango", esperado])

    def test_modo_desconocido(self):
        self.assertEqual(self.archivo.clasificar("otro", self.fila), ["sin referencia"] * 3)

    def test_dos_muestras_en_una_practica(self):
        estados = self.archivo.clasificar("Manual", self.fila)
        sesion = self.archivo.guardar(None, self.fila, estados)
        self.fila.update(tiempo_s=1, AT_ppm=501)
        self.archivo.guardar(sesion, self.fila, estados)
        filas = self.archivo.db.execute(
            "SELECT practica_id, AT_ppm FROM muestras ORDER BY tiempo_s").fetchall()
        self.assertEqual(filas, [(sesion, 500), (sesion, 501)])


if __name__ == "__main__":
    unittest.main()
