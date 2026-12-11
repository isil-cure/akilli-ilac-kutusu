from http.server import BaseHTTPRequestHandler, HTTPServer

alarm_durumu = "OFF"

HTML_SAYFA = """<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Akıllı İlaç Kutusu Kontrolü</title>
  <style>
    body { font-family: Arial, sans-serif; text-align: center; margin-top: 60px; background: #f4f6f8; }
    .kart { background: white; max-width: 380px; margin: auto; padding: 30px; border-radius: 14px; box-shadow: 0 4px 12px rgba(0,0,0,0.1); }
    button { width: 100%; padding: 15px; margin: 10px 0; font-size: 16px; border: none; border-radius: 8px; cursor: pointer; color: white; font-weight: bold; }
    .on { background: #d93025; }
    .off { background: #1e8e3e; }
  </style>
</head>
<body>
  <div class="kart">
    <h2>Akıllı İlaç Kutusu</h2>
    <p>Mevcut Alarm Durumu: <strong id="durumYazi">{DURUM}</strong></p>
    <button class="on" onclick="komutGonder('on')">İlaç Alarmını Başlat (ON)</button>
    <button class="off" onclick="komutGonder('off')">Alarmı Kapat (OFF)</button>
  </div>
  <script>
    function komutGonder(yol) {
      fetch('/' + yol + '?t=' + Date.now(), { cache: 'no-store' })
        .then(r => r.text())
        .then(yeniDurum => {
          document.getElementById('durumYazi').innerText = yeniDurum;
        })
        .catch(() => alert('Sunucuya ulasilamadi! VS Code acik mi kontrol et.'));
    }
  </script>
</body>
</html>"""


class IlacSunucusu(BaseHTTPRequestHandler):
    def do_GET(self):
        global alarm_durumu
        yol = self.path.split("?")[0]

        if yol == "/durum":
            self.yanit_ver(alarm_durumu, "text/plain")
            return

        if yol == "/on":
            alarm_durumu = "ON"
            print(">>> TELEFONDAN KOMUT GELDI: ALARM ON")
            self.yanit_ver(alarm_durumu, "text/plain")
            return

        if yol == "/off":
            alarm_durumu = "OFF"
            print(">>> TELEFONDAN KOMUT GELDI: ALARM OFF")
            self.yanit_ver(alarm_durumu, "text/plain")
            return

        self.yanit_ver(HTML_SAYFA.replace("{DURUM}", alarm_durumu), "text/html")

    def yanit_ver(self, icerik, tip):
        self.send_response(200)
        self.send_header("Content-type", f"{tip}; charset=utf-8")
        self.send_header(
            "Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"
        )
        self.end_headers()
        self.wfile.write(icerik.encode("utf-8"))

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    sunucu = HTTPServer(("0.0.0.0", 8080), IlacSunucusu)
    print("Sunucu http://172.20.10.8:8080 adresinde calisiyor...")
    sunucu.serve_forever()
