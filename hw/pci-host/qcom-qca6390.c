/*
 * QCA6390: PCIe endpoint, MHI start-up and the firmware's QMI service.
 * SPDX-License-Identifier: GPL-2.0-only
 *
 * Linux v6.12 drivers/bus/mhi/{common.h,host}, net/qrtr and drivers/net/
 * wireless/ath/ath11k/{pci,mhi,qmi}.c describe the registers, the rings and the
 * messages; OpenBSD's if_qwx_pci.c agrees and names what it saw on this chip.
 *
 * The model fetches the images that the driver offers with the card's own DMA
 * and checks their form. It does not run them and cannot check their
 * signature. What the running firmware does up to "start in mission mode" is
 * modelled here: the MHI control and IPCR channels, QRTR's name service and
 * the WLFW service. There is no radio, copy engine or data path, so the last
 * request (WLAN_MODE) gets QMI's own error "not supported".
 * The offsets of the BHI, channel and event blocks, the size of the memory
 * that the firmware asks for and its version are this model's choice.
 */
#include "qemu/osdep.h"
#include "hw/pci-host/qcom-sm8250-pcie.h"
#include "hw/pci/msi.h"
#include "hw/pci/pci_device.h"
#include "hw/pci/pcie.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qemu/units.h"

OBJECT_DECLARE_SIMPLE_TYPE(Qca6390State, QCOM_QCA6390)

#define BAR_SIZE (1 * MiB)
#define BOOT_NS (1 * SCALE_MS)
#define CHANNELS 128
#define WAKE_DOORBELL 127
#define RING_ELEMENT 16
#define CONTEXT 44                  /* bytes of a channel, event or command context */
#define SBL_MAX (1 * MiB)
#define IMAGE_MAX (16 * MiB)
#define QUEUE_MAX 16

enum {
    MHI_CFG = 0x10, MHI_CHDBOFF = 0x18, MHI_ERDBOFF = 0x20,
    MHI_BHIOFF = 0x28, MHI_BHIEOFF = 0x2c, MHI_CTRL = 0x38, MHI_STATUS = 0x48,
    MHI_CCABAP = 0x58, MHI_ECABAP = 0x60, MHI_CRCBAP = 0x68, MHI_CRDB = 0x70,
    MHI_LIMITS = 0x80, MHI_LIMITS_END = 0xa4,
    HW_VERSION = 0x224,
    BHIE = 0x324,                   /* ath11k's PCIE_TXVECDB... are at BHIE + 0x3c... */
    BHIE_TXVEC = BHIE + 0x2c, BHIE_TXDB = BHIE + 0x3c, BHIE_TXSTATUS = BHIE + 0x44,
    BHIE_RXVEC = BHIE + 0x60, BHIE_RXDB = BHIE + 0x70, BHIE_RXSTATUS = BHIE + 0x78,
    MHI_CHDB = 0x400, MHI_ERDB = 0x800, BHI = 0x1000,
    BHI_IMGADDR = BHI + 0x08, BHI_IMGSIZE = BHI + 0x10, BHI_IMGTXDB = BHI + 0x18,
    BHI_INTVEC = BHI + 0x20, BHI_EXECENV = BHI + 0x28, BHI_STATUS = BHI + 0x2c,
    SOC_WAKE = 0x3004, SOC_GLOBAL_RESET = 0x3008, WINDOW = 0x310c,
    SCRATCH_WAKE = 0x4040, WINDOW_START = 0x80000,
};

enum { CTRL_RESET = BIT(1), STATUS_READY = BIT(0), STATUS_SYSERR = BIT(2) };
enum { STATE_RESET, STATE_READY, STATE_M0, STATE_M3 = 5, STATE_SYS_ERR = 0xff };
enum { EE_PBL, EE_SBL, EE_AMSS };
enum { TRANSFER_DONE = 2u << 30, TRANSFER_ERROR = 3u << 30, SEQUENCE = BIT(30) - 1 };
enum { CMD_RESET = 16, CMD_STOP = 17, CMD_START = 18 };
enum { EV_STATE = 0x20, EV_COMMAND = 0x21, EV_TRANSFER = 0x22, EV_EE = 0x40 };
enum { CC_SUCCESS = 1, CC_EOT = 2, CC_BAD_ELEMENT = 0x11 };
enum { CH_ENABLED = 1, CH_RUNNING = 2, CH_STOPPED = 4 };
enum { TO_DEVICE = 1, FROM_DEVICE = 2 };
enum { IPCR_OUT = 20, IPCR_IN = 21 };
enum { BOOT_IDLE, BOOT_SBL, BOOT_AMSS };

/* Registers of the chip behind the window that drivers write before or after the start. */
static const struct {
    uint32_t address, reset;
    bool read_clears;
} soc_registers[] = {
    { 0x01e08228 },                 /* PCIE_PCIE_INT_ALL_CLEAR */
    { 0x01e081b0, 0x111 },          /* PCIE_PCIE_PARF_LTSSM: enabled, L0 */
    { 0x01e402bc },                 /* GCC_GCC_PCIE_HOT_RST */
    { 0x01e0c0ac },                 /* QSERDES_COM_SYSCLK_EN_SEL */
    { 0x01e0c628 },                 /* PCS_OSC_DTCT_CONFIG1, 2 and 4 */
    { 0x01e0c62c },
    { 0x01e0c634 },
    { 0x01f8031c },                 /* WLAON_QFPROM_PWR_CTRL */
    { 0x01f80500 },                 /* PCIE_Q6_COOKIE */
    { 0x01f80504 },                 /* WLAON_WARM_SW_ENTRY */
    { 0x01f8060c, 0, true },        /* WLAON_SOC_RESET_CAUSE */
};

typedef struct QcaChannel {
    uint64_t base, size, rp, wp;
    uint32_t event_ring;
    uint8_t direction, state;
} QcaChannel;

typedef struct QcaRegisters {
    uint32_t cfg, status, ee;
    uint32_t contexts[6];           /* channel, event and command context pairs */
    uint32_t limits[(MHI_LIMITS_END - MHI_LIMITS) / 4 + 1];
    uint32_t image[3];              /* BHI image address pair and size */
    uint32_t intvec, bhi_status;
    uint32_t txvec[3], txdb, txstatus;
    uint32_t rxvec[3], rxdb;
    uint32_t doorbell_high[CHANNELS];
    uint32_t command_high;
    uint64_t command_rp;
    uint32_t window, wake, scratch, global_reset;
    uint32_t soc[ARRAY_SIZE(soc_registers)];
    QcaChannel channel[CHANNELS];
    bool greeted;
} QcaRegisters;

struct Qca6390State {
    PCIDevice parent_obj;
    MemoryRegion bar;
    QcaRegisters regs;
    QEMUTimer *boot_timer;
    unsigned boot;
    GQueue *to_host;                /* of GByteArray: no buffer of the host was free */
};

static void refuse(const char *what, uint64_t value)
{
    qemu_log_mask(LOG_GUEST_ERROR, TYPE_QCOM_QCA6390 ": %s (0x%" PRIx64 ")\n",
                  what, value);
}

static bool fetch(Qca6390State *s, uint64_t address, void *data, size_t size)
{
    return pci_dma_read(PCI_DEVICE(s), address, data, size) == MEMTX_OK;
}

static bool store(Qca6390State *s, uint64_t address, const void *data, size_t size)
{
    return pci_dma_write(PCI_DEVICE(s), address, data, size) == MEMTX_OK;
}

static void interrupt(Qca6390State *s, uint32_t vector)
{
    PCIDevice *dev = PCI_DEVICE(s);

    if (msi_enabled(dev) && vector < msi_nr_vectors_allocated(dev)) {
        msi_notify(dev, vector);
    }
}

static void set_state(Qca6390State *s, uint32_t state)
{
    s->regs.status = state << 8 | (state == STATE_READY ? STATUS_READY : 0) |
                     (state == STATE_SYS_ERR ? STATUS_SYSERR : 0);
}

static void system_error(Qca6390State *s, const char *what, uint64_t value)
{
    refuse(what, value);
    set_state(s, STATE_SYS_ERR);
    interrupt(s, s->regs.intvec);
}

static uint64_t context_base(Qca6390State *s, unsigned table)
{
    return s->regs.contexts[table * 2] |
           (uint64_t)s->regs.contexts[table * 2 + 1] << 32;
}

static bool in_ring(uint64_t base, uint64_t size, uint64_t pointer)
{
    return pointer >= base && pointer - base < size &&
           !((pointer - base) % RING_ELEMENT);
}

static bool ring_valid(uint64_t base, uint64_t size)
{
    /* The device finds the start of a ring by its alignment. */
    return size >= 2 * RING_ELEMENT && size <= MiB && is_power_of_2(size) &&
           !(base & (size - 1));
}

static uint64_t ring_next(uint64_t base, uint64_t size, uint64_t pointer)
{
    pointer += RING_ELEMENT;
    return pointer == base + size ? base : pointer;
}

static void post_event(Qca6390State *s, unsigned ring, uint64_t pointer,
                       uint8_t type, uint8_t code, uint8_t channel, uint16_t size)
{
    uint64_t context = context_base(s, 1) + ring * CONTEXT;
    uint64_t base, bytes, rp, wp;
    uint8_t c[CONTEXT], e[RING_ELEMENT];

    if (ring >= ((s->regs.cfg >> 16) & 0xff) || !fetch(s, context, c, sizeof(c))) {
        system_error(s, "no such event ring", ring);
        return;
    }
    base = ldq_le_p(c + 12);
    bytes = ldq_le_p(c + 20);
    rp = ldq_le_p(c + 28);
    wp = ldq_le_p(c + 36);
    if (ldl_le_p(c + 4) != 1 || !ring_valid(base, bytes) ||
        !in_ring(base, bytes, rp) || !in_ring(base, bytes, wp)) {
        system_error(s, "bad event ring context", context);
        return;
    }
    if (rp == wp) {
        system_error(s, "event ring overflow", ring);
        return;
    }
    stq_le_p(e, pointer);
    stl_le_p(e + 8, size | (uint32_t)code << 24);
    stl_le_p(e + 12, (uint32_t)type << 16 | (uint32_t)channel << 24);
    stq_le_p(c + 28, ring_next(base, bytes, rp));
    if (!store(s, rp, e, sizeof(e)) || !store(s, context + 28, c + 28, 8)) {
        system_error(s, "cannot write the event ring", rp);
        return;
    }
    interrupt(s, ldl_le_p(c + 8)); /* interrupt moderation is not modelled */
}

/* ---- the firmware's messages ---- */

static void flush_to_host(Qca6390State *s)
{
    QcaChannel *c = &s->regs.channel[IPCR_IN];

    while (c->state == CH_RUNNING && c->direction == FROM_DEVICE &&
           c->rp != c->wp && !g_queue_is_empty(s->to_host)) {
        g_autoptr(GByteArray) packet = g_queue_pop_head(s->to_host);
        uint64_t at = c->rp;
        uint8_t e[RING_ELEMENT];

        if (!fetch(s, at, e, sizeof(e)) || (ldl_le_p(e + 12) >> 16 & 0xff) != 2 ||
            (ldl_le_p(e + 8) & 0xffff) < packet->len ||
            !store(s, ldq_le_p(e), packet->data, packet->len)) {
            system_error(s, "bad receive element", at);
            return;
        }
        c->rp = ring_next(c->base, c->size, at);
        post_event(s, c->event_ring, at, EV_TRANSFER, CC_EOT, IPCR_IN, packet->len);
    }
}

enum { QRTR_DATA = 1, QRTR_HELLO = 2, QRTR_NEW_SERVER = 4, QRTR_RESUME_TX = 7,
       QRTR_HEADER = 32, FIRMWARE_NODE = 7, FIRMWARE_PORT = 1 };
#define QRTR_CONTROL UINT32_C(0xfffffffe)
enum { QMI_REQUEST = 0, QMI_RESPONSE = 2, QMI_INDICATION = 4, QMI_HEADER = 7 };
enum { QMI_MALFORMED = 1, QMI_BAD_STATE = 90, QMI_NOT_SUPPORTED = 94 };
enum {
    WLFW_IND_REGISTER = 0x20, WLFW_MODE = 0x22, WLFW_CFG = 0x23, WLFW_CAP = 0x24,
    WLFW_BDF_DOWNLOAD = 0x25, WLFW_INI = 0x2f, WLFW_HOST_CAP = 0x34,
    WLFW_REQUEST_MEM = 0x35, WLFW_RESPOND_MEM = 0x36, WLFW_MEM_READY = 0x37,
    WLFW_INIT_DONE = 0x38, WLFW_M3_INFO = 0x3c,
};

static void put32(GByteArray *a, uint32_t value)
{
    value = cpu_to_le32(value);
    g_byte_array_append(a, (uint8_t *)&value, 4);
}

static void put_tlv(GByteArray *a, uint8_t type, const void *value, uint16_t size)
{
    uint8_t head[3] = { type, size, size >> 8 };

    g_byte_array_append(a, head, sizeof(head));
    g_byte_array_append(a, value, size);
}

static void qrtr_send(Qca6390State *s, uint32_t type, uint32_t port,
                      uint32_t to_node, uint32_t to_port, const void *data, size_t size)
{
    GByteArray *a = g_byte_array_new();
    static const uint8_t zero[4];

    if (g_queue_get_length(s->to_host) == QUEUE_MAX) {
        g_byte_array_unref(a);
        system_error(s, "the host takes no messages", QUEUE_MAX);
        return;
    }
    put32(a, 1); /* version */
    put32(a, type);
    put32(a, FIRMWARE_NODE);
    put32(a, port);
    put32(a, 0); /* no confirmation wanted */
    put32(a, size);
    put32(a, to_node);
    put32(a, to_port);
    g_byte_array_append(a, data, size);
    g_byte_array_append(a, zero, -size & 3);
    g_queue_push_tail(s->to_host, a);
    flush_to_host(s);
}

static void qmi_send(Qca6390State *s, const uint8_t *request_header, uint8_t type,
                     uint16_t transaction, uint16_t message, const GByteArray *body)
{
    g_autoptr(GByteArray) a = g_byte_array_new();
    uint8_t h[QMI_HEADER] = { type };

    stw_le_p(h + 1, transaction);
    stw_le_p(h + 3, message);
    stw_le_p(h + 5, body->len);
    g_byte_array_append(a, h, sizeof(h));
    g_byte_array_append(a, body->data, body->len);
    qrtr_send(s, QRTR_DATA, FIRMWARE_PORT, ldl_le_p(request_header + 8),
              ldl_le_p(request_header + 12), a->data, a->len);
}

/* The value of a TLV, or NULL; *valid says whether all TLVs fit. */
static const uint8_t *find_tlv(const uint8_t *p, size_t size, uint8_t type,
                               size_t *length, bool *valid)
{
    const uint8_t *found = NULL;

    *valid = true;
    while (size) {
        size_t n = size < 3 ? size : lduw_le_p(p + 1);

        if (size < 3 || n > size - 3) {
            *valid = false;
            return NULL;
        }
        if (*p == type && !found) {
            found = p + 3;
            *length = n;
        }
        p += 3 + n;
        size -= 3 + n;
    }
    return found;
}

static const struct { uint32_t size, type; } firmware_memory[] = {
    { 7 * MiB, 1 },                 /* HOST_DDR */
    { 512 * KiB, 4 },               /* CAL_DB */
};

/* Whether the host gave exactly the memory asked for, and the card reaches it. */
static bool memory_given(Qca6390State *s, const uint8_t *v, size_t size)
{
    uint8_t probe[4];

    if (!v || size != 1 + 17 * ARRAY_SIZE(firmware_memory) ||
        *v++ != ARRAY_SIZE(firmware_memory)) {
        return false;
    }
    for (size_t i = 0; i < ARRAY_SIZE(firmware_memory); i++, v += 17) {
        uint64_t address = ldq_le_p(v);

        if (ldl_le_p(v + 8) != firmware_memory[i].size ||
            ldl_le_p(v + 12) != firmware_memory[i].type || address & 0xfff ||
            !fetch(s, address, probe, sizeof(probe)) ||
            !fetch(s, address + firmware_memory[i].size - 4, probe, sizeof(probe))) {
            return false;
        }
    }
    return true;
}

static void qmi_request(Qca6390State *s, const uint8_t *header, const uint8_t *p, size_t size)
{
    g_autoptr(GByteArray) reply = g_byte_array_new();
    g_autoptr(GByteArray) extra = g_byte_array_new();
    g_autoptr(GByteArray) more = g_byte_array_new();
    uint16_t transaction, message, error = 0, indication = 0;
    uint8_t result[4], number[8];
    const uint8_t *v;
    size_t n = 0;
    bool valid;

    if (size < QMI_HEADER || *p != QMI_REQUEST || lduw_le_p(p + 5) != size - QMI_HEADER) {
        refuse("not a QMI request", size);
        return;
    }
    transaction = lduw_le_p(p + 1);
    message = lduw_le_p(p + 3);
    p += QMI_HEADER;
    size -= QMI_HEADER;
    v = find_tlv(p, size, message == WLFW_BDF_DOWNLOAD ? 0x13 : 1, &n, &valid);
    if (!valid) {
        error = QMI_MALFORMED;
    } else {
        switch (message) {
        case WLFW_IND_REGISTER:
        case WLFW_INI:
        case WLFW_CFG:
            break;
        case WLFW_HOST_CAP:
            indication = WLFW_REQUEST_MEM;
            g_byte_array_append(more, (uint8_t[]){ ARRAY_SIZE(firmware_memory) }, 1);
            for (size_t i = 0; i < ARRAY_SIZE(firmware_memory); i++) {
                put32(more, firmware_memory[i].size);
                put32(more, firmware_memory[i].type);
                g_byte_array_append(more, (uint8_t[]){ 0 }, 1); /* no mem_cfg */
            }
            break;
        case WLFW_RESPOND_MEM:
            if (memory_given(s, v, n)) {
                indication = WLFW_MEM_READY;
            } else {
                error = QMI_MALFORMED;
            }
            break;
        case WLFW_CAP:
            stl_le_p(number, 0);            /* chip and family */
            stl_le_p(number + 4, 0xb);
            put_tlv(extra, 0x10, number, 8);
            stl_le_p(number, 0xff);         /* board: not programmed */
            put_tlv(extra, 0x11, number, 4);
            stl_le_p(number, UINT32_MAX);   /* SoC */
            put_tlv(extra, 0x12, number, 4);
            put_tlv(extra, 0x14, "QEMU", 4); /* build */
            break;
        case WLFW_BDF_DOWNLOAD:
            if (!v || n < 2 || lduw_le_p(v) != n - 2) {
                error = QMI_MALFORMED;
            }
            break;
        case WLFW_M3_INFO:
            if (v && n == 8 && fetch(s, ldq_le_p(v), number, 4)) {
                indication = WLFW_INIT_DONE;
            } else {
                error = QMI_MALFORMED;
            }
            break;
        case WLFW_MODE:
        default:
            qemu_log_mask(LOG_UNIMP, TYPE_QCOM_QCA6390
                          ": WLFW request 0x%x is not modelled\n", message);
            error = QMI_NOT_SUPPORTED;
        }
    }
    stw_le_p(result, !!error);
    stw_le_p(result + 2, error);
    put_tlv(reply, 2, result, sizeof(result));
    if (!error) {
        g_byte_array_append(reply, extra->data, extra->len);
    }
    qmi_send(s, header, QMI_RESPONSE, transaction, message, reply);
    if (indication) {
        g_autoptr(GByteArray) body = g_byte_array_new();

        if (more->len) {
            put_tlv(body, 1, more->data, more->len);
        }
        qmi_send(s, header, QMI_INDICATION, 0, indication, body);
    }
}

static void from_host(Qca6390State *s, const uint8_t *p, size_t size)
{
    uint32_t type, bytes;
    uint8_t server[20];

    if (size < QRTR_HEADER || ldl_le_p(p) != 1 ||
        ldl_le_p(p + 24) != FIRMWARE_NODE) {
        refuse("not a QRTR packet of version 1 for this node", size);
        return;
    }
    type = ldl_le_p(p + 4);
    bytes = ldl_le_p(p + 20);
    if (bytes > size - QRTR_HEADER) {
        refuse("QRTR packet longer than its transfer", bytes);
        return;
    }
    switch (type) {
    case QRTR_HELLO:                /* WLFW version 1, instance 1 */
        stl_le_p(server, QRTR_NEW_SERVER);
        stl_le_p(server + 4, 0x45);
        stl_le_p(server + 8, 1 << 8 | 1);
        stl_le_p(server + 12, FIRMWARE_NODE);
        stl_le_p(server + 16, FIRMWARE_PORT);
        qrtr_send(s, QRTR_NEW_SERVER, QRTR_CONTROL, ldl_le_p(p + 8), QRTR_CONTROL,
                  server, sizeof(server));
        break;
    case QRTR_RESUME_TX:
        break;
    case QRTR_DATA:
        if (ldl_le_p(p + 28) == FIRMWARE_PORT) {
            qmi_request(s, p, p + QRTR_HEADER, bytes);
            break;
        }
        /* fall through */
    default:
        refuse("QRTR packet for nothing", type);
    }
}

/* ---- MHI rings ---- */

static void channel_doorbell(Qca6390State *s, unsigned number, uint64_t wp)
{
    QcaChannel *c = &s->regs.channel[number];

    if (number == WAKE_DOORBELL) {
        return; /* the device stays awake */
    }
    if (c->state != CH_RUNNING || !in_ring(c->base, c->size, wp)) {
        system_error(s, "doorbell of a stopped channel or outside its ring", number);
        return;
    }
    c->wp = wp;
    if (number == IPCR_IN) {
        if (!s->regs.greeted) {
            uint8_t hello[20] = { QRTR_HELLO };

            s->regs.greeted = true;
            qrtr_send(s, QRTR_HELLO, QRTR_CONTROL, UINT32_MAX, QRTR_CONTROL,
                      hello, sizeof(hello));
        }
        flush_to_host(s);
        return;
    }
    while (c->rp != c->wp && c->state == CH_RUNNING) {
        g_autofree uint8_t *data = NULL;
        uint64_t at = c->rp;
        uint8_t e[RING_ELEMENT];
        uint32_t size, flags;

        if (!fetch(s, at, e, sizeof(e))) {
            system_error(s, "cannot read a transfer element", at);
            return;
        }
        size = ldl_le_p(e + 8) & 0xffff;
        flags = ldl_le_p(e + 12);
        if ((flags >> 16 & 0xff) != 2 || flags & 1) {
            system_error(s, "transfer element of an unmodelled kind", flags);
            return;
        }
        data = g_malloc(MAX(size, 1));
        if (!fetch(s, ldq_le_p(e), data, size)) {
            system_error(s, "cannot read a packet", ldq_le_p(e));
            return;
        }
        c->rp = ring_next(c->base, c->size, at);
        post_event(s, c->event_ring, at, EV_TRANSFER, CC_EOT, number, size);
        from_host(s, data, size);
    }
}

static bool channel_command(Qca6390State *s, unsigned command, unsigned number)
{
    uint64_t context = context_base(s, 0) + number * CONTEXT;
    QcaChannel *c = &s->regs.channel[number];
    uint8_t v[CONTEXT];
    uint32_t state;

    if (number != IPCR_OUT && number != IPCR_IN) {
        qemu_log_mask(LOG_UNIMP, TYPE_QCOM_QCA6390 ": channel %u\n", number);
        return false;
    }
    if (!fetch(s, context, v, sizeof(v))) {
        return false;
    }
    if (command == CMD_START) {
        QcaChannel n = {
            .base = ldq_le_p(v + 12), .size = ldq_le_p(v + 20),
            .rp = ldq_le_p(v + 28), .wp = ldq_le_p(v + 28),
            .event_ring = ldl_le_p(v + 8), .direction = ldl_le_p(v + 4),
            .state = CH_RUNNING,
        };

        if ((ldl_le_p(v) & 0xff) != CH_ENABLED || !ring_valid(n.base, n.size) ||
            !in_ring(n.base, n.size, n.rp) ||
            n.direction != (number == IPCR_OUT ? TO_DEVICE : FROM_DEVICE)) {
            refuse("bad channel context", number);
            return false;
        }
        *c = n;
        state = CH_RUNNING;
    } else {
        state = command == CMD_STOP ? CH_STOPPED : 0;
        c->state = state;
    }
    stl_le_p(v, (ldl_le_p(v) & ~0xff) | state);
    return store(s, context, v, 4);
}

static void command_doorbell(Qca6390State *s, uint64_t wp)
{
    uint64_t context = context_base(s, 2), base, bytes;
    uint8_t c[CONTEXT], e[RING_ELEMENT];

    if (s->regs.ee != EE_AMSS || !fetch(s, context, c, sizeof(c))) {
        system_error(s, "command without a running firmware", s->regs.ee);
        return;
    }
    base = ldq_le_p(c + 12);
    bytes = ldq_le_p(c + 20);
    if (!s->regs.command_rp) {
        s->regs.command_rp = ldq_le_p(c + 28);
    }
    if (!ring_valid(base, bytes) || !in_ring(base, bytes, wp) ||
        !in_ring(base, bytes, s->regs.command_rp)) {
        system_error(s, "bad command ring", wp);
        return;
    }
    while (s->regs.command_rp != wp) {
        uint64_t at = s->regs.command_rp;
        uint32_t v;
        bool good;

        if (!fetch(s, at, e, sizeof(e))) {
            system_error(s, "cannot read a command", at);
            return;
        }
        v = ldl_le_p(e + 12);
        switch (v >> 16 & 0xff) {
        case CMD_START:
        case CMD_STOP:
        case CMD_RESET:
            good = channel_command(s, v >> 16 & 0xff, v >> 24);
            break;
        default:
            good = false;
        }
        s->regs.command_rp = ring_next(base, bytes, at);
        stq_le_p(c + 28, s->regs.command_rp);
        store(s, context + 28, c + 28, 8);
        post_event(s, 0, at, EV_COMMAND, good ? CC_SUCCESS : CC_BAD_ELEMENT, v >> 24, 0);
    }
}

/* ---- start ---- */

static bool image_begins_well(const uint8_t *p)
{
    return !memcmp(p, "\177ELF", 4);
}

static bool fetch_image(Qca6390State *s, uint64_t address, uint32_t size, bool first)
{
    uint8_t page[4096];

    for (uint32_t done = 0; done < size; done += sizeof(page)) {
        if (!fetch(s, address + done, page, MIN(sizeof(page), size - done)) ||
            (first && !done && !image_begins_well(page))) {
            return false;
        }
    }
    return true;
}

static void start_boot(Qca6390State *s, unsigned stage)
{
    s->boot = stage;
    timer_mod(s->boot_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + BOOT_NS);
}

static void bhi_transfer(Qca6390State *s, uint32_t sequence)
{
    uint64_t address = s->regs.image[0] | (uint64_t)s->regs.image[1] << 32;
    uint32_t size = s->regs.image[2];
    bool good = s->regs.ee == EE_PBL && s->boot == BOOT_IDLE && size >= 4096 &&
                size <= SBL_MAX && fetch_image(s, address, size, true);

    s->regs.bhi_status = (good ? TRANSFER_DONE : TRANSFER_ERROR) | (sequence & SEQUENCE);
    if (good) {
        start_boot(s, BOOT_SBL);
    } else {
        refuse("no boot image by BHI", address);
        interrupt(s, s->regs.intvec);
    }
}

static void bhie_transfer(Qca6390State *s, uint32_t sequence)
{
    uint64_t table = s->regs.txvec[0] | (uint64_t)s->regs.txvec[1] << 32;
    uint32_t bytes = s->regs.txvec[2];
    uint64_t total = 0;
    bool good = s->regs.ee == EE_SBL && s->boot == BOOT_IDLE && bytes &&
                bytes <= 4096 && !(bytes % 16);

    for (uint32_t i = 0; good && i < bytes; i += 16) {
        uint8_t v[16];
        uint64_t size;

        good = fetch(s, table + i, v, sizeof(v));
        size = good ? ldq_le_p(v + 8) : 0;
        total += size;
        good = size && size <= IMAGE_MAX && total <= IMAGE_MAX &&
               fetch_image(s, ldq_le_p(v), size, !i);
    }
    s->regs.txdb = sequence;
    s->regs.txstatus = (good ? TRANSFER_DONE : TRANSFER_ERROR) | (sequence & SEQUENCE);
    if (good) {
        start_boot(s, BOOT_AMSS);
    } else {
        refuse("no firmware image by BHIE", table);
    }
    interrupt(s, s->regs.intvec);
}

static void boot_step(void *opaque)
{
    Qca6390State *s = opaque;
    unsigned stage = s->boot;

    s->boot = BOOT_IDLE;
    if (stage == BOOT_SBL) {
        s->regs.ee = EE_SBL;
        set_state(s, STATE_READY);
        interrupt(s, s->regs.intvec);
    } else if (stage == BOOT_AMSS) {
        s->regs.ee = EE_AMSS;
        if (s->regs.status >> 8 == STATE_M0) {
            post_event(s, 0, 0, EV_EE, EE_AMSS, 0, 0);
        }
    }
}

/* MHI's own reset: the rings are gone, the firmware stays. */
static void mhi_reset(Qca6390State *s)
{
    QcaRegisters *r = &s->regs;

    set_state(s, STATE_RESET);
    r->intvec = 0;
    memset(r->contexts, 0, sizeof(r->contexts));
    memset(r->image, 0, sizeof(r->image));
    memset(r->channel, 0, sizeof(r->channel));
    r->command_rp = 0;
    r->greeted = false;
    g_queue_clear_full(s->to_host, (GDestroyNotify)g_byte_array_unref);
}

static void chip_reset(Qca6390State *s)
{
    timer_del(s->boot_timer);
    s->boot = BOOT_IDLE;
    memset(&s->regs, 0, sizeof(s->regs));
    s->regs.cfg = CHANNELS;
    for (size_t i = 0; i < ARRAY_SIZE(soc_registers); i++) {
        s->regs.soc[i] = soc_registers[i].reset;
    }
    g_queue_clear_full(s->to_host, (GDestroyNotify)g_byte_array_unref);
}

static void control(Qca6390State *s, uint32_t value)
{
    unsigned state = value >> 8 & 0xff, now = s->regs.status >> 8;

    if (value & CTRL_RESET) {
        mhi_reset(s);
        return;
    }
    if (state == STATE_M0 && (now == STATE_READY || now == STATE_M3)) {
        set_state(s, STATE_M0);
        post_event(s, 0, 0, EV_STATE, STATE_M0, 0, 0);
        if (now == STATE_READY) {
            post_event(s, 0, 0, EV_EE, s->regs.ee, 0, 0);
        }
    } else if (state == STATE_M3 && now == STATE_M0) {
        set_state(s, STATE_M3);
        post_event(s, 0, 0, EV_STATE, STATE_M3, 0, 0);
    } else if (state != now) {
        system_error(s, "unmodelled change of the MHI state", value);
    }
}

/* ---- registers ---- */

static uint32_t *plain(QcaRegisters *r, hwaddr off)
{
    if (off >= MHI_CCABAP && off <= MHI_CRCBAP + 4) {
        return &r->contexts[(off - MHI_CCABAP) / 4];
    }
    if (off >= MHI_LIMITS && off <= MHI_LIMITS_END) {
        return &r->limits[(off - MHI_LIMITS) / 4];
    }
    if (off >= BHI_IMGADDR && off <= BHI_IMGSIZE) {
        return &r->image[(off - BHI_IMGADDR) / 4];
    }
    if (off >= BHIE_TXVEC && off < BHIE_TXVEC + 12) {
        return &r->txvec[(off - BHIE_TXVEC) / 4];
    }
    if (off >= BHIE_RXVEC && off < BHIE_RXVEC + 12) {
        return &r->rxvec[(off - BHIE_RXVEC) / 4];
    }
    if (off >= WINDOW_START) {
        uint32_t address = (r->window & 0x3f) << 19 | (off & (WINDOW_START - 1));

        for (size_t i = 0; i < ARRAY_SIZE(soc_registers); i++) {
            if (soc_registers[i].address == address && r->window & BIT(30)) {
                return &r->soc[i];
            }
        }
        return NULL;
    }
    switch (off) {
    case MHI_CFG:
        return &r->cfg;
    case BHI_INTVEC:
        return &r->intvec;
    case WINDOW:
        return &r->window;
    case SOC_WAKE:
        return &r->wake;
    case SCRATCH_WAKE:
        return &r->scratch;
    default:
        return NULL;
    }
}

static MemTxResult qca_read(void *opaque, hwaddr off, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    Qca6390State *s = opaque;
    uint32_t *reg = plain(&s->regs, off);

    *value = 0;
    if (reg) {
        *value = *reg;
        if (reg >= s->regs.soc && reg < s->regs.soc + ARRAY_SIZE(soc_registers) &&
            soc_registers[reg - s->regs.soc].read_clears) {
            *reg = 0;
        }
        return MEMTX_OK;
    }
    switch (off) {
    case MHI_CHDBOFF:
        *value = MHI_CHDB;
        break;
    case MHI_ERDBOFF:
        *value = MHI_ERDB;
        break;
    case MHI_BHIOFF:
        *value = BHI;
        break;
    case MHI_BHIEOFF:
        *value = BHIE;
        break;
    case MHI_CTRL:
        *value = s->regs.status & 0xff00;
        break;
    case MHI_STATUS:
        *value = s->regs.status;
        break;
    case HW_VERSION:
        *value = 0x200; /* 2.0 */
        break;
    case BHI_EXECENV:
        *value = s->regs.ee;
        break;
    case BHI_STATUS:
        *value = s->regs.bhi_status;
        break;
    case BHIE_TXDB:
        *value = s->regs.txdb;
        break;
    case BHIE_TXSTATUS:
        *value = s->regs.txstatus;
        break;
    case BHIE_RXDB:
        *value = s->regs.rxdb;
        break;
    case SOC_GLOBAL_RESET:
        *value = s->regs.global_reset;
        break;
    case BHIE_RXSTATUS:
        break; /* no crash dump */
    default:
        qemu_log_mask(LOG_UNIMP, TYPE_QCOM_QCA6390
                      ": unsupported read at 0x%" HWADDR_PRIx
                      ", window 0x%x\n", off, s->regs.window);
        return MEMTX_ERROR;
    }
    return MEMTX_OK;
}

static MemTxResult qca_write(void *opaque, hwaddr off, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    Qca6390State *s = opaque;
    QcaRegisters *r = &s->regs;
    uint32_t *reg = plain(r, off);
    bool rings = r->status >> 8 == STATE_M0;

    if (reg == &r->cfg) {
        r->cfg = CHANNELS | (value & 0xffff0000); /* the channels are fixed */
        return MEMTX_OK;
    }
    if (reg) {
        *reg = value;
        return MEMTX_OK;
    }
    if (off >= MHI_CHDB && off < MHI_CHDB + 8 * CHANNELS) {
        unsigned channel = (off - MHI_CHDB) / 8;

        if (off & 4) {
            r->doorbell_high[channel] = value;
        } else if (rings) {
            channel_doorbell(s, channel, value | (uint64_t)r->doorbell_high[channel] << 32);
        } else {
            refuse("channel doorbell before M0", off);
        }
        return MEMTX_OK;
    }
    if (off >= MHI_ERDB && off < MHI_ERDB + 8 * 255) {
        return MEMTX_OK; /* events are posted with the context's own write pointer */
    }
    switch (off) {
    case MHI_CTRL:
        control(s, value);
        break;
    case MHI_STATUS:
        break; /* read-only */
    case MHI_CRDB + 4:
        r->command_high = value;
        break;
    case MHI_CRDB:
        if (rings) {
            command_doorbell(s, value | (uint64_t)r->command_high << 32);
        } else {
            refuse("command doorbell before M0", value);
        }
        break;
    case BHI_IMGTXDB:
        bhi_transfer(s, value);
        break;
    case BHI_STATUS:
        r->bhi_status = value;
        break;
    case BHIE_TXDB:
        if (value & SEQUENCE) {
            bhie_transfer(s, value);
        } else {
            r->txdb = value;
        }
        break;
    case BHIE_TXSTATUS:
        r->txstatus = value;
        break;
    case BHIE_RXDB:
        r->rxdb = value;
        break;
    case BHIE_RXVEC + 12:
    case BHIE_RXVEC + 20:
    case BHIE_RXSTATUS:
        break; /* drivers clear the whole block */
    case SOC_GLOBAL_RESET:
        if (value & 1 && !(r->global_reset & 1)) {
            chip_reset(s);
            set_state(s, STATE_SYS_ERR); /* so seen on the chip, until MHI's reset */
        }
        r->global_reset = value & 1;
        break;
    default:
        qemu_log_mask(LOG_UNIMP, TYPE_QCOM_QCA6390
                      ": unsupported write at 0x%" HWADDR_PRIx
                      ", window 0x%x\n", off, r->window);
        return MEMTX_ERROR;
    }
    return MEMTX_OK;
}

static const MemoryRegionOps qca_ops = {
    .read_with_attrs = qca_read,
    .write_with_attrs = qca_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 4, .max_access_size = 4 },
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

static void qca_reset(DeviceState *dev)
{
    chip_reset(QCOM_QCA6390(dev));
}

static void qca_realize(PCIDevice *dev, Error **errp)
{
    Qca6390State *s = QCOM_QCA6390(dev);

    if (msi_init(dev, 0x50, 32, true, false, errp) < 0) {
        return;
    }
    /* The internal bus is private. Guests see a downstream endpoint. */
    if (pcie_cap_init(dev, 0x70, PCI_EXP_TYPE_ENDPOINT, 0, errp) < 0) {
        msi_uninit(dev);
        return;
    }
    s->boot_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, boot_step, s);
    s->to_host = g_queue_new();
    memory_region_init_io(&s->bar, OBJECT(dev), &qca_ops, s,
                          "qca6390-bar0", BAR_SIZE);
    pci_register_bar(dev, 0, PCI_BASE_ADDRESS_MEM_TYPE_64, &s->bar);
}

static void qca_exit(PCIDevice *dev)
{
    Qca6390State *s = QCOM_QCA6390(dev);

    timer_free(s->boot_timer);
    g_queue_free_full(s->to_host, (GDestroyNotify)g_byte_array_unref);
    pcie_cap_exit(dev);
    msi_uninit(dev);
}

static void qca_class_init(ObjectClass *klass, const void *data)
{
    PCIDeviceClass *pc = PCI_DEVICE_CLASS(klass);
    DeviceClass *dc = DEVICE_CLASS(klass);

    pc->vendor_id = 0x17cb;
    pc->device_id = 0x1101;
    pc->subsystem_vendor_id = 0x17cb;
    pc->subsystem_id = 0x0108;
    pc->class_id = PCI_CLASS_NETWORK_OTHER;
    pc->realize = qca_realize;
    pc->exit = qca_exit;
    dc->user_creatable = false;
    device_class_set_legacy_reset(dc, qca_reset);
}

static const TypeInfo qca_info = {
    .name = TYPE_QCOM_QCA6390,
    .parent = TYPE_PCI_DEVICE,
    .instance_size = sizeof(Qca6390State),
    .class_init = qca_class_init,
    .interfaces = (const InterfaceInfo[]) {
        { INTERFACE_PCIE_DEVICE },
        { }
    },
};

static void qca_register_types(void)
{
    type_register_static(&qca_info);
}
type_init(qca_register_types)
