/* FCT station status output. Requirement: docs/pcb_uart.md. Transmit only. */
#ifndef FCT_UART_H
#define FCT_UART_H

typedef struct {
    unsigned char state;      /* firmware state machine */
    unsigned char sump;       /* percent */
    unsigned char tank;       /* percent */
    unsigned char inputs;     /* "sin": raw sensor inputs, bits in Part B */
    unsigned char flow;       /* 0 / 1 */
    unsigned char motor;      /* 0 / 1 */
    unsigned char relays;     /* "rly": relay / output pin bits */
    unsigned char sw;         /* 0 / 1 */
    unsigned int leds;        /* LED signals driven on, bits in Part B */
    unsigned char fault;      /* fault flags */
} fct_status_t;

/* You provide this: queue or send one byte on the UART. */
void fct_putc(char c);

/* Call every 5 s and once at power-up. uid points to the chip's unique ID bytes. */
void fct_send_id(const char *variant, const char *fw, const unsigned char *uid,
                 unsigned char uid_len);

/* Call every 1 s from the main loop, not from an interrupt. */
void fct_send_stat(const fct_status_t *s);

#endif
