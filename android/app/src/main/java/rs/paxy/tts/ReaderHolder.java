package rs.paxy.tts;

import android.content.Context;

/** Jedan Reader za ceo proces — preživi zatvaranje ekrana, rotaciju i odlazak u pozadinu. */
public final class ReaderHolder {

    private static Reader instance;

    private ReaderHolder() {
    }

    public static synchronized Reader get(Context c) {
        if (instance == null) {
            instance = new Reader();
            instance.attach(c.getApplicationContext());
        }
        return instance;
    }

    public static synchronized Reader peek() {
        return instance;
    }
}
