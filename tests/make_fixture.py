"""Build tests/fixtures/pbc_spec.pdf: a small synthetic hardware spec with known facts.

Known ground truth (used by tests):
  - 9 signals in a table that continues onto the next page, + header/footer boilerplate
  - FSM: IDLE -> WAIT_DATA -> WRITE -> DONE -> IDLE, ERROR state, reset state IDLE
  - Registers CTRL (0x00) and STATUS (0x04) with field tables
  - Deliberate gaps: no statement on in_valid dropping before in_ready; data width 32 vs 64 conflict;
    STATUS.COUNT is 4 bits but the buffer holds up to 16 packets; no priority between in_last and overflow
    in WRITE; how irq_err / STATUS.OVF are cleared is not stated; dma_req/dma_ack handshake rules missing
"""
import sys
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ss = getSampleStyleSheet()
H1, H2, P = ss["Heading1"], ss["Heading2"], ss["BodyText"]


def tbl(rows):
    t = Table(rows, repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 8),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey)]))
    return t


def footer(c, d):
    c.saveState()
    c.setFont("Helvetica", 8)
    c.drawString(40, 20, f"Acme Silicon - Company Confidential - Page {d.page}")
    c.drawString(40, A4[1] - 25, "PBC Specification Rev 1.2")
    c.restoreState()


def build(out: Path):
    s = []
    s += [Paragraph("Packet Buffer Controller (PBC) Specification", ss["Title"]),
          Paragraph("1 Introduction", H1),
          Paragraph("The Packet Buffer Controller (PBC) accepts packets from an upstream streaming interface, stores them "
                    "in an on-chip SRAM buffer and forwards them to the downstream Direct Memory Access (DMA) engine. It exists "
                    "to decouple the line-rate receive path from the bursty DMA path.", P),
          Paragraph("The PBC is intended for network interface cards that need up to 16 packets of elasticity. It is "
                    "designed to run at 500 MHz in the core clock domain.", P),
          Paragraph("2 Revision History", H1),
          tbl([["Rev", "Date", "Change"], ["1.0", "2026-01-10", "Initial"], ["1.2", "2026-06-02", "Added STATUS"]]),
          Paragraph("3 Interfaces", H1),
          Paragraph("Table 1: PBC external signals", P),
          tbl([["Signal", "Direction", "Width", "Clock", "Reset", "Description"],
               ["clk", "input", "1", "-", "-", "Core clock, 500 MHz"],
               ["rst_n", "input", "1", "-", "-", "Active-low asynchronous reset"],
               ["in_valid", "input", "1", "clk", "0", "Upstream data valid"],
               ["in_ready", "output", "1", "clk", "0", "PBC can accept data"],
               ["in_data", "input", "[31:0]", "clk", "-", "Upstream packet data"]]),
          PageBreak(),
          tbl([["Signal", "Direction", "Width", "Clock", "Reset", "Description"],
               ["in_last", "input", "1", "clk", "0", "Last beat of packet"],
               ["dma_req", "output", "1", "clk", "0", "Request to DMA engine"],
               ["dma_ack", "input", "1", "clk", "-", "DMA engine accepted request"],
               ["irq_err", "output", "1", "clk", "0", "Error interrupt, level high"]]),
          Paragraph("4 Architecture", H1),
          Paragraph("The PBC consists of three blocks: the Ingress Unit, the Buffer SRAM and the Egress Unit. The Ingress "
                    "Unit receives beats on in_data and writes them to the Buffer SRAM. The Egress Unit reads complete "
                    "packets from the Buffer SRAM and raises dma_req to the DMA engine. The control FSM in the Ingress "
                    "Unit decides when a packet is complete. The in_data bus is 64 bits wide.", P),
          Paragraph("5 Operation", H1),
          Paragraph("5.1 Ingress State Machine", H2),
          Paragraph("The ingress FSM has five states: IDLE, WAIT_DATA, WRITE, DONE and ERROR. After reset the FSM is in "
                    "IDLE. In IDLE, when in_valid is asserted the FSM goes to WAIT_DATA. In WAIT_DATA, when the buffer has "
                    "space the FSM goes to WRITE and asserts in_ready. In WRITE, when in_last is high the FSM goes to DONE. "
                    "From DONE the FSM returns to IDLE in the next cycle. If the buffer overflows in WRITE, the FSM goes to "
                    "ERROR and asserts irq_err. ERROR is left only by reset. When the FSM enters ERROR, STATUS.OVF is set "
                    "and irq_err is asserted.", P),
          Paragraph("5.2 Handshake Timing", H2),
          Paragraph("A beat is transferred on the rising edge of clk when in_valid and in_ready are both high. in_ready "
                    "is asserted one cycle after in_valid. While in_ready is low the upstream must hold in_data stable. "
                    "The latency from in_last to dma_req is 2 cycles.", P),
          Paragraph("5.3 Backpressure", H2),
          Paragraph("When the buffer is full the PBC deasserts in_ready and the upstream stalls. The spec owner has not "
                    "decided whether partial packets are dropped on overflow.", P),
          Paragraph("5.4 Control", H2),
          Paragraph("When CTRL.EN is 0 the PBC deasserts in_ready and ignores in_valid. Writing 1 to CTRL.FLUSH empties "
                    "the buffer and clears STATUS.COUNT. The PBC must not assert dma_req while the buffer is empty.", P),
          Paragraph("6 Registers", H1),
          Paragraph("Table 2: Register map", P),
          tbl([["Name", "Offset", "Access", "Reset", "Description"],
               ["CTRL", "0x00", "RW", "0x0000_0001", "Control register"],
               ["STATUS", "0x04", "RO", "0x0000_0000", "Status register"]]),
          Paragraph("Table 3: CTRL register fields", P),
          tbl([["Bits", "Field", "Access", "Reset", "Description"],
               ["0", "EN", "RW", "1", "Enable the PBC"],
               ["1", "FLUSH", "W1C", "0", "Flush the buffer"],
               ["31:2", "RSVD", "RO", "0", "Reserved"]]),
          Paragraph("Table 4: STATUS register fields", P),
          tbl([["Bits", "Field", "Access", "Reset", "Description"],
               ["3:0", "COUNT", "RO", "0", "Number of packets in buffer"],
               ["5", "OVF", "RO", "0", "Overflow occurred"]]),
          Spacer(1, 12),
          Paragraph("7 Legal", H1),
          Paragraph("This document is provided as is without warranty. Trademarks belong to their owners.", P)]
    SimpleDocTemplate(str(out), pagesize=A4).build(s, onFirstPage=footer, onLaterPages=footer)


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "fixtures" / "pbc_spec.pdf")
    out.parent.mkdir(parents=True, exist_ok=True)
    build(out)
    print(out)
