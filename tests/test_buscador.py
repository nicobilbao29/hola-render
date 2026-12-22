import sqlite3
import tempfile
import unittest

from app import create_app


class BuscadorTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.app = create_app(dict(TESTING=True, DATA_DIR=self.temp.name, SECRET_KEY='tests'))
        with sqlite3.connect(self.app.config['DATABASE']) as c:
            c.execute("INSERT INTO catalogo_categorias (nombre) VALUES ('Rompecabezas')")
            cat = c.execute("SELECT id FROM catalogo_categorias WHERE nombre='Rompecabezas'").fetchone()[0]
            for nombre in ('Puzzle Árboles 1000 Piezas', 'Polera Niña Estampada', 'Chal de Fiesta'):
                c.execute("INSERT INTO catalogo_productos (nombre,precio,stock,categoria_id) VALUES (?,9990,1,?)", (nombre, cat))

    def tearDown(self):
        self.temp.cleanup()

    def buscar(self, q):
        html = self.app.test_client().get('/catalogo', query_string={'q': q}).get_data(as_text=True)
        return [n for n in ('Puzzle Árboles', 'Polera Niña', 'Chal de Fiesta') if n in html]

    def test_sin_tildes_plurales_y_en_cualquier_orden(self):
        self.assertEqual(self.buscar('arbol'), ['Puzzle Árboles'])
        self.assertEqual(self.buscar('PUZZLES arboles'), ['Puzzle Árboles'])
        self.assertEqual(self.buscar('nina polera'), ['Polera Niña'])
        self.assertEqual(self.buscar('rompecabezas'), ['Puzzle Árboles', 'Polera Niña', 'Chal de Fiesta'])  # por categoría
        self.assertEqual(self.buscar('chal rojo'), [])
