// Emits only idle/resume edges. Never binds a keyboard or reads input events.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wayland-client.h>
#include "idle-client.h"

static struct wl_seat *seat;
static struct ext_idle_notifier_v1 *notifier;

static void add(void *data, struct wl_registry *r, uint32_t id, const char *name, uint32_t v) {
    if (!seat && !strcmp(name, "wl_seat"))
        seat = wl_registry_bind(r, id, &wl_seat_interface, 1);
    if (!strcmp(name, "ext_idle_notifier_v1"))
        notifier = wl_registry_bind(r, id, &ext_idle_notifier_v1_interface, 1);
}
static void removed(void *data, struct wl_registry *r, uint32_t id) {}
static void idle(void *data, struct ext_idle_notification_v1 *n) { putchar('I'); }
static void resume(void *data, struct ext_idle_notification_v1 *n) { putchar('R'); }

int main(int argc, char **argv) {
    const struct wl_registry_listener registry = {add, removed};
    const struct ext_idle_notification_v1_listener listener = {idle, resume};
    struct wl_display *d = wl_display_connect(NULL);
    if (!d) return 1;
    setbuf(stdout, NULL);
    wl_registry_add_listener(wl_display_get_registry(d), &registry, NULL);
    if (wl_display_roundtrip(d) < 0 || !seat || !notifier) return 1;
    if (argc == 2 && !strcmp(argv[1], "--probe")) return 0;
    struct ext_idle_notification_v1 *n =
        ext_idle_notifier_v1_get_idle_notification(notifier, 300000, seat);
    ext_idle_notification_v1_add_listener(n, &listener, NULL);
    while (wl_display_dispatch(d) >= 0) {}
    return 1;
}
