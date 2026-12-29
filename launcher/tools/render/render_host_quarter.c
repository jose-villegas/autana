/* Keep display_quarter_now strong because some MinGW linkers leave a weak call unresolved. */
#include "display/display.h"
#include "render_host.h"

static int display_quarter;

void
render_host_set_display_quarter(int quarter) {
    display_quarter = quarter;
}

int
display_quarter_now(void) {
    return display_quarter;
}
