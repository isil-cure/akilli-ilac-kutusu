"""Türkiye saat dilimine (Europe/Istanbul) göre otomatik ilaç alarmı zamanlayıcısı."""

import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")


def istanbul_simdi() -> datetime:
    """Sunucu dünyanın neresinde çalışırsa çalışsın Türkiye saatini döndürür."""
    return datetime.now(ISTANBUL_TZ)


def otomatik_alarm_kontrol_et(db, simdi: datetime | None = None) -> list[dict]:
    """
    Kayıtlı ilaç saatlerini Türkiye saatiyle karşılaştırır.
    Saati gelen ve bugün henüz tetiklenmemiş kayıt varsa alarmı otomatik 'ON' yapar.
    """
    anlik = simdi if simdi is not None else istanbul_simdi()
    bugun_tarih = anlik.strftime("%Y-%m-%d")
    simdi_dakika = anlik.hour * 60 + anlik.minute

    tetiklenenler = []
    saatler = db.saatleri_listele()

    for kayit in saatler:
        if not kayit.get("aktif", True):
            continue

        if kayit.get("son_tetiklenme_tarihi") == bugun_tarih:
            continue

        try:
            st, dk = map(int, kayit["saat"].split(":"))
        except (ValueError, KeyError):
            continue

        hedef_dakika = st * 60 + dk
        fark = simdi_dakika - hedef_dakika

        tetiklenmeli = False
        if fark == 0:
            tetiklenmeli = True
        elif fark == 1:
            # Sunucu tam ilaç dakikasında yeniden başladıysa 1 dk tolerans penceresi;
            # ancak az önce geçmiş dakikaya eklenen kaydın yanlış çalmasını önler.
            olusturulma = kayit.get("olusturulma_zamani", "")
            if not olusturulma.startswith(bugun_tarih):
                tetiklenmeli = True
            else:
                try:
                    olusturulma_saati = olusturulma.split(" ")[1][:5]
                    ost, odk = map(int, olusturulma_saati.split(":"))
                    if (ost * 60 + odk) <= hedef_dakika:
                        tetiklenmeli = True
                except (IndexError, ValueError):
                    pass

        if tetiklenmeli:
            basarili = db.otomatik_tetikleme_isle(kayit["id"], bugun_tarih)
            if basarili:
                print(
                    f">>> [OTOMATIK ALARM - {anlik.strftime('%H:%M:%S')}] "
                    f"İlaç saati geldi: {kayit['saat']} ({kayit['etiket']}) -> ALARM ON"
                )
                tetiklenenler.append(kayit)

    return tetiklenenler


def sonraki_ilac_hesapla(saatler: list[dict], simdi: datetime | None = None) -> dict:
    """Bir sonraki aktif ilaç saatini ve kalan saniyeyi Türkiye saatine göre hesaplar."""
    aktif_saatler = [s for s in saatler if s.get("aktif", True)]
    if not aktif_saatler:
        return {
            "sonraki_saat": None,
            "sonraki_etiket": None,
            "kalan_saniye": None,
            "yarin_mi": False,
        }

    aktif_saatler.sort(key=lambda x: x["saat"])
    anlik = simdi if simdi is not None else istanbul_simdi()
    simdi_saniye = anlik.hour * 3600 + anlik.minute * 60 + anlik.second

    for kayit in aktif_saatler:
        st, dk = map(int, kayit["saat"].split(":"))
        hedef_saniye = st * 3600 + dk * 60
        if hedef_saniye > simdi_saniye:
            return {
                "sonraki_saat": kayit["saat"],
                "sonraki_etiket": kayit["etiket"],
                "kalan_saniye": hedef_saniye - simdi_saniye,
                "yarin_mi": False,
            }

    ilk = aktif_saatler[0]
    st, dk = map(int, ilk["saat"].split(":"))
    kalan_saniye = (24 * 3600 - simdi_saniye) + (st * 3600 + dk * 60)
    return {
        "sonraki_saat": ilk["saat"],
        "sonraki_etiket": ilk["etiket"],
        "kalan_saniye": kalan_saniye,
        "yarin_mi": True,
    }


def arka_plan_zamanlayici_baslat(db, kontrol_araligi_sn: int = 5) -> threading.Thread:
    """
    Telefon kapalı olsa bile bulut sunucusunda sürekli çalışarak ilaç saatlerini
    takip eden arka plan iş parçacığını (daemon thread) başlatır.
    """

    def _dongu():
        while True:
            try:
                otomatik_alarm_kontrol_et(db)
            except Exception as hata:  # pylint: disable=broad-exception-caught
                print(f"[ZAMANLAYICI UYARI] Saat kontrolü sırasında hata: {hata}")
            time.sleep(kontrol_araligi_sn)

    is_parcacigi = threading.Thread(
        target=_dongu, name="IlacZamanlayiciThread", daemon=True
    )
    is_parcacigi.start()
    return is_parcacigi
