/* Builds the ID and STAT lines without printf, to stay small on an 8-bit MCU. */
#include "fct_uart.h"

static unsigned char sum; /* XOR of the text between '$' and '*' */
static unsigned char sequence;

static char hex_digit(unsigned char value)
{
    return (char)(value < 10 ? '0' + value : 'A' + value - 10);
}

static void put(char c)
{
    sum ^= (unsigned char)c;
    fct_putc(c);
}

static void put_text(const char *text)
{
    while (*text) {
        put(*text++);
    }
}

static void put_number(unsigned int value)
{
    char digits[5];
    unsigned char count = 0;
    do {
        digits[count++] = (char)('0' + value % 10);
        value /= 10;
    } while (value);
    while (count) {
        put(digits[--count]);
    }
}

static void put_hex(unsigned long value, unsigned char digits)
{
    while (digits) {
        digits--;
        put(hex_digit((unsigned char)((value >> (digits * 4)) & 0x0F)));
    }
}

static void put_field(unsigned int value)
{
    put(',');
    put_number(value);
}

static void put_hex_field(unsigned int value, unsigned char digits)
{
    put(',');
    put_hex(value, digits);
}

static void begin(const char *type)
{
    fct_putc('$');
    sum = 0;
    put_text(type);
}

static void finish(void)
{
    const unsigned char check = sum;
    fct_putc('*');
    fct_putc(hex_digit((unsigned char)(check >> 4)));
    fct_putc(hex_digit((unsigned char)(check & 0x0F)));
    fct_putc('\r');
    fct_putc('\n');
}

void fct_send_id(const char *variant, const char *fw, const unsigned char *uid,
                 unsigned char uid_len)
{
    unsigned char i;
    begin("ID");
    put(',');
    put_text(variant);
    put(',');
    put_text(fw);
    put(',');
    for (i = 0; i < uid_len; i++) {
        put_hex(uid[i], 2);
    }
    finish();
}

void fct_send_stat(const fct_status_t *s)
{
    begin("STAT");
    put_field(sequence++);
    put_field(s->state);
    put_field(s->sump);
    put_field(s->tank);
    put_hex_field(s->inputs, 2);
    put_field(s->flow);
    put_field(s->motor);
    put_hex_field(s->relays, 1);
    put_field(s->sw);
    put_hex_field(s->leds, 4);
    put_hex_field(s->fault, 2);
    finish();
}
