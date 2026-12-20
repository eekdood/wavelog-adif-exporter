from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from urllib.parse import parse_qs, urlsplit


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        query = parse_qs(urlsplit(self.path).query)
        if self.headers.get('Authorization') != 'Bearer integration-token' or query.get('format') != ['adif']:
            self.send_error(403)
            return
        number = int(query['page'][0])
        if number not in (1, 2):
            self.send_error(400)
            return
        body = {'data': {'exported': 1, 'adif': f'<ADIF_VER:5>3.1.7<EOH>\n<CALL:4>W{number}AW<EOR>\n'},
                'meta': {'page': number, 'count': 1, 'total': 2, 'has_more': number == 1}}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


HTTPServer(('0.0.0.0', 8000), Handler).serve_forever()
