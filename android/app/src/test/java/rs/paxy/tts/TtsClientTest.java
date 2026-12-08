package rs.paxy.tts;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import java.util.List;

public class TtsClientTest {

    @Test
    public void urlImaFormatITekst() {
        String u = TtsClient.buildUrl("http://192.168.1.50:8781", "Mašina za veš.", "dragana", "pcm16");
        assertTrue(u.startsWith("http://192.168.1.50:8781/tts?fmt=pcm16&text="));
        assertTrue(u.contains("&voice=dragana"));
        assertTrue("dijakritika mora biti URL-encoded", u.contains("%C5%A1") || u.contains("%C5%A0"));
    }

    @Test
    public void prazanBaseKoristiDefault() {
        assertEquals(TtsClient.DEFAULT_BASE + "/health", TtsClient.healthUrl("  "));
    }

    @Test
    public void healthUrlSkidaVisakKose() {
        assertEquals("http://x:1/health", TtsClient.healthUrl("http://x:1/"));
    }

    @Test
    public void deliNaRecenice() {
        List<String> p = TtsClient.splitSentences(
                "Prva rečenica je sasvim dovoljno dugačka za sebe. Druga je takođe dovoljno dugačka! Treća rečenica?");
        assertEquals(3, p.size());
        assertEquals("Prva rečenica je sasvim dovoljno dugačka za sebe.", p.get(0));
        assertEquals("Treća rečenica?", p.get(2));
    }

    @Test
    public void kratkeSeSpajaju() {
        // "Da." i "Naravno." su prekratki da budu zasebni zahtevi
        List<String> p = TtsClient.splitSentences("Da. Naravno. Idemo dalje sa dužom rečenicom koja nosi smisao.");
        assertTrue("kratki isečci se spajaju", p.size() <= 2);
    }

    @Test
    public void svakiKomadJeZatvoren() {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < 60; i++) {
            sb.append("reč").append(i).append(' ');
        }
        for (String s : TtsClient.splitSentences(sb.toString())) {
            char c = s.charAt(s.length() - 1);
            assertTrue("komad mora da se završi interpunkcijom: " + s, c == '.' || c == '!' || c == '?');
        }
    }

    @Test
    public void kratkeTackeNePravePrazneKomade() {
        List<String> p = TtsClient.splitSentences("npr. ovo je test.");
        assertEquals(1, p.size());
    }

    @Test
    public void dugackoTekstSeDeliNaKomade() {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < 160; i++) {          // ~800 znakova bez interpunkcije
            sb.append("reč").append(i).append(' ');
        }
        List<String> p = TtsClient.splitSentences(sb.toString());
        assertTrue("dug tekst mora biti podeljen", p.size() >= 2);
        for (String s : p) {
            assertTrue("komad ne sme biti ogroman", s.length() <= TtsClient.MAX_CHUNK + 1);
        }
    }

    @Test
    public void godinaNePrekidaRecenicu() {
        // "2025. godine" je jedan zahtev — inače se čuje pauza posle godine
        List<String> p = TtsClient.splitSentences(
                "Sastanak je zakazan za 10. decembra 2025. godine u podne.");
        assertEquals(1, p.size());
    }

    @Test
    public void datumNePrekidaRecenicu() {
        List<String> p = TtsClient.splitSentences(
                "Objavljeno je 10. decembra 2025. godine na sajtu fakulteta.");
        assertEquals(1, p.size());
    }

    @Test
    public void tackaPosleBrojaSveJednoDeliKadSlediVelikoSlovo() {
        List<String> p = TtsClient.splitSentences("Bilo ih je 5. Sutra idemo dalje u grad.");
        assertEquals(2, p.size());
    }

    @Test
    public void deoVan2025Godine() {
        List<String> p = TtsClient.splitSentences("Do 2025. doneli su nove propise o radu.");
        assertEquals(1, p.size());
    }

    @Test
    public void dateHelperPrepoznajeMesec() {
        String s = "10. decembra 2025. godine";
        assertTrue(TtsClient.numberDotContinuesDate(s, 2));      // posle "10"
        assertTrue(TtsClient.numberDotContinuesDate(s, 18));     // posle "2025"
    }

    @Test
    public void tackaPredMalimSlovomNePrekidaRecenicu() {
        // posle tačke malo slovo => rečenica teče dalje, jedan zahtev (bez lažne pauze)
        List<String> p = TtsClient.splitSentences(
                "Prva rečenica je gotova. druga nastavlja istu misao u istom pasusu.");
        assertEquals(1, p.size());
        assertEquals(
                "Prva rečenica je gotova. druga nastavlja istu misao u istom pasusu.", p.get(0));
    }

    @Test
    public void tackaPredVelikimSlovomOstajeKrajRecenice() {
        List<String> p = TtsClient.splitSentences(
                "Prva rečenica je gotova. Druga počinje velikim slovom i teče dalje.");
        assertEquals(2, p.size());
        assertTrue(p.get(0).endsWith("."));
    }

    @Test
    public void continesLowerHelper() {
        String s = "Prva rečenica. druga";
        assertTrue(TtsClient.sentenceContinuesLower(s, 13));
        String t = "Prva rečenica. Druga";
        assertTrue(!TtsClient.sentenceContinuesLower(t, 13));
    }

    @Test
    public void jednoslovnaSkracenicaNePrekidaRecenicu() {
        // „g." je skraćenica od godina — jedno slovo + tačka nikad nije kraj rečenice
        List<String> p = TtsClient.splitSentences(
                "To se desilo prošle g. i niko nije reagovao na vreme.");
        assertEquals(1, p.size());
    }

    @Test
    public void prazanTekstNemaKomada() {
        assertTrue(TtsClient.splitSentences("   ").isEmpty());
        assertTrue(TtsClient.splitSentences(null).isEmpty());
    }

    @Test
    public void skracenicaNePrekidaRecenicu() {
        List<String> p = TtsClient.splitSentences(
                "Na stranici piše npr. ovo je dovoljno dug primer za test.");
        assertEquals(1, p.size());
    }

    @Test
    public void stranaNePrekidaRecenicu() {
        List<String> p = TtsClient.splitSentences(
                "Vidi str. 5 u priručniku koji je zaista debeo.");
        assertEquals(1, p.size());
    }
}
