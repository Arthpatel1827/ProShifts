"use client";

// Whether the manager sidebar is collapsed to icons (desktop). Remembered in this browser.
import { useCallback, useSyncExternalStore } from "react";

const KEY = "proshifts.sidebarCollapsed";
const EVENT = "proshifts:sidebar";

function read(): boolean {
    try {
        return window.localStorage.getItem(KEY) === "1";
    } catch {
        return false;
    }
}

function subscribe(cb: () => void) {
    window.addEventListener(EVENT, cb);
    window.addEventListener("storage", cb);
    return () => {
        window.removeEventListener(EVENT, cb);
        window.removeEventListener("storage", cb);
    };
}

export function useSidebarCollapsed(): [boolean, () => void] {
    const collapsed = useSyncExternalStore(subscribe, read, () => false);
    const toggle = useCallback(() => {
        try {
            window.localStorage.setItem(KEY, read() ? "0" : "1");
        } catch {
            /* private mode: the toggle just won't be remembered */
        }
        window.dispatchEvent(new Event(EVENT));
    }, []);
    return [collapsed, toggle];
}
