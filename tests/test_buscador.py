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


class BuscadorAyudaTest(BuscadorTest):
    def html(self, **qs):
        return self.app.test_client().get('/catalogo', query_string=qs).get_data(as_text=True)

    def test_si_no_esta_en_la_categoria_busca_en_todo(self):
        with sqlite3.connect(self.app.config['DATABASE']) as c:
            c.execute("INSERT INTO catalogo_categorias (nombre) VALUES ('Juegos')")
            juegos = c.execute("SELECT id FROM catalogo_categorias WHERE nombre='Juegos'").fetchone()[0]
        html = self.html(q='chal', categoria=str(juegos))
        self.assertIn('Chal de Fiesta', html)
        self.assertIn('No había en esa categoría', html)

    def test_palabra_mal_escrita_sugiere_la_parecida(self):
        html = self.html(q='chla')
        self.assertIn('Chal de Fiesta', html)
        self.assertIn('resultados para «chal»', html)
        self.assertNotIn('Puzzle', self.html(q='xyzxyz'))
