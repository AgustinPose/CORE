import io, os, tempfile, unittest
os.environ['CORE_DB_PATH'] = tempfile.mktemp(suffix='.db')
import app
app.init_db()

class CoreAPITest(unittest.TestCase):
    def setUp(self):
        self.client=app.app.test_client()
        conn=app.db()
        conn.execute('DELETE FROM note_links'); conn.execute('DELETE FROM note_tags'); conn.execute('DELETE FROM notes'); conn.execute('DELETE FROM tags')
        conn.commit(); conn.close()
    def test_health_and_note_lifecycle(self):
        self.assertEqual(self.client.get('/api/health').status_code,200)
        created=self.client.post('/api/notes',json={'content':'Una idea útil','title':'Prueba','tags':['idea']})
        self.assertEqual(created.status_code,201); note=created.get_json(); self.assertEqual(note['status'],'Inbox')
        self.assertEqual(self.client.get('/api/notes?status=Inbox').get_json()['total'],1)
        updated=self.client.put('/api/notes/'+str(note['id']),json={'status':'Procesada','tags':['estrategia']})
        self.assertEqual(updated.status_code,200); self.assertEqual(updated.get_json()['tags'],['estrategia'])
        self.assertEqual(self.client.delete('/api/notes/'+str(note['id'])).status_code,204)

    def test_links_and_markdown_export(self):
        first=self.client.post('/api/notes',json={'title':'Origen','content':'Contenido'}).get_json()
        second=self.client.post('/api/notes',json={'title':'Destino','content':'Relacionado'}).get_json()
        linked=self.client.post(f"/api/notes/{first['id']}/links",json={'target_note_id':second['id'],'relationship':'Amplía'})
        self.assertEqual(linked.status_code,201)
        links=self.client.get(f"/api/notes/{first['id']}/links").get_json()
        self.assertEqual(links[0]['relationship'],'Amplía')
        exported=self.client.get(f"/api/notes/{first['id']}/export/markdown")
        self.assertEqual(exported.status_code,200)
        self.assertIn(b'title: "Origen"',exported.data)

    def test_backup_restores_links(self):
        one=self.client.post('/api/notes',json={'title':'A','content':'uno'}).get_json()
        two=self.client.post('/api/notes',json={'title':'B','content':'dos'}).get_json()
        self.client.post(f"/api/notes/{one['id']}/links",json={'target_note_id':two['id']})
        backup=self.client.get('/api/export/json').get_json()
        restored=self.client.post('/api/restore/json',json={**backup,'confirm_replace':True})
        self.assertEqual(restored.status_code,200)
        notes=self.client.get('/api/notes').get_json()['notes']
        restored_one=next(note for note in notes if note['title']=='A')
        self.assertEqual(len(self.client.get(f"/api/notes/{restored_one['id']}/links").get_json()),1)

    def test_upload_and_export_image(self):
        note=self.client.post('/api/notes',json={'title':'Con foto','content':'Imagen adjunta'}).get_json()
        uploaded=self.client.post(f"/api/notes/{note['id']}/images",data={'images':(io.BytesIO(b'fake-image'), 'foto.png', 'image/png')},content_type='multipart/form-data')
        self.assertEqual(uploaded.status_code,201)
        image_id=uploaded.get_json()['note']['images'][0]['id']
        self.assertEqual(self.client.get(f'/api/images/{image_id}').data,b'fake-image')
        self.assertEqual(len(self.client.get('/api/export/json').get_json()['images']),1)
        self.assertEqual(self.client.post(f'/api/images/{image_id}/transcribe').status_code,503)

    def test_generation_requires_configured_key(self):
        note=self.client.post('/api/notes',json={'title':'Base','content':'Contenido base'}).get_json()
        self.assertEqual(self.client.post(f"/api/notes/{note['id']}/generate",json={'format':'Guion'}).status_code,503)

if __name__=='__main__': unittest.main()
