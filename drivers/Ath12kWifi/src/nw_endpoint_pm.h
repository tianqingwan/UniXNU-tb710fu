/* Worker-only, included by nw_wifi.c after the board and radio are ready.
 * Pin: ath12k v7.0.14, 458c6079fc1d41d564c37679c8ace02cd83ee817.
 * Keep the root port, BAR and DMA mappings. Do not tear down a live BT rail. */
#ifndef NW_ENDPOINT_PM_H
#define NW_ENDPOINT_PM_H

static struct ath12k_base *nw_pm_base(bool preflight) {
  if (!pci_started || !g_hw || !g_hw->priv || !nw_board || !nw_board->cfg_read || !nw_board->cfg_write ||
      nw_board->device_id != 0x1107 || !nw_board->msi_cap) return NULL;
  struct ath12k_hw *ah = g_hw->priv;
  if (!ah->num_radio || (ah->state != ATH12K_HW_STATE_OFF &&
                         !(preflight && ah->state == ATH12K_HW_STATE_ON))) return NULL;
  struct ath12k *ar = ath12k_ah_to_ar(ah, 0);
  if (!ar || !ar->ab) return NULL;
  struct ath12k_base *ab = ar->ab;
  /* ath12k_core_continue_suspend_resume() also returns zero for a skip. */
  if (!ab->hw_params || !ab->hw_params->supports_suspend ||
      ab->hw_rev != ATH12K_HW_WCN7850_HW20 || !ab->num_radios ||
      ab->pdevs[0].ar != ar || ar->ah != ah || !ath12k_pci_priv(ab)->mhi_ctrl)
    return NULL;
  return ab;
}

static bool nw_pm_online(struct ath12k_base *ab) {
  struct ath12k_pci *p = ath12k_pci_priv(ab);
  return test_bit(ATH12K_PCI_FLAG_INIT_DONE, &p->flags) &&
         test_bit(ATH12K_MHI_INIT, &p->mhi_state) &&
         test_bit(ATH12K_MHI_POWER_ON, &p->mhi_state) &&
         p->mhi_ctrl->mhi_ctxt && !ab->is_reset &&
         test_bit(ATH12K_FLAG_CE_IRQ_ENABLED, &ab->dev_flags) &&
         test_bit(ATH12K_FLAG_EXT_IRQ_ENABLED, &ab->dev_flags) &&
         !test_bit(ATH12K_FLAG_RECOVERY, &ab->dev_flags) &&
         !test_bit(ATH12K_FLAG_CRASH_FLUSH, &ab->dev_flags) &&
         !test_bit(ATH12K_FLAG_QMI_FAIL, &ab->dev_flags);
}

static bool nw_pm_stopped(struct ath12k_base *ab) {
  struct ath12k_pci *p = ath12k_pci_priv(ab);
  /* v7.0.14 drivers/bus/mhi/host/internal.h MHI_PM_DISABLE = BIT(0). */
  return !test_bit(ATH12K_PCI_FLAG_INIT_DONE, &p->flags) &&
         !test_bit(ATH12K_MHI_INIT, &p->mhi_state) &&
         !test_bit(ATH12K_MHI_POWER_ON, &p->mhi_state) &&
         !test_bit(ATH12K_FLAG_EXT_IRQ_ENABLED, &ab->dev_flags) &&
         !test_bit(ATH12K_FLAG_CE_IRQ_ENABLED, &ab->dev_flags) &&
         !p->mhi_ctrl->mhi_ctxt && p->mhi_ctrl->pm_state == 1 &&
         !atomic_read(&p->mhi_ctrl->pending_pkts);
}

/* Config reads are real PCIe transactions, unlike shim pci_clear_master().
 * Leave MEM enabled. Write only the low command bits, with zeroes in the
 * upper W1C status half. Validate BAR0 before permitting endpoint DMA. */
static int nw_pm_error(struct nw_wifi_pm *pm, u32 issue, u32 detail, int rc) {
  nw_pm_note(pm, issue, detail);
  return rc;
}

static int nw_pm_cfg(struct nw_wifi_pm *pm, bool first, u32 *cmd) {
  u32 id = 0, bar = 0, high = 0, msi = 0;
  *cmd = 0;
  if (nw_board->cfg_read(0, 4, &id) || id != 0x110717cb)
    return nw_pm_error(pm, NW_PMI_PCI_ID, id == ~0u, -EIO);
  if (nw_board->cfg_read(0x10, 4, &bar) || !(bar & ~15u) || bar == ~0u ||
      (!first && bar != pm->bar))
    return nw_pm_error(pm, NW_PMI_PCI_BAR, bar == ~0u, -EIO);
  if ((bar & 4u) && (nw_board->cfg_read(0x14, 4, &high) || high))
    return nw_pm_error(pm, NW_PMI_PCI_HIGH, high == ~0u, -EIO);
  if (nw_board->cfg_read(PCI_COMMAND, 2, cmd) || *cmd == 0xffff || !(*cmd & 2u))
    return nw_pm_error(pm, NW_PMI_CMD, *cmd & 0xffffu, -EIO);
  if (nw_board->cfg_read(nw_board->msi_cap + PCI_MSI_FLAGS, 2, &msi) || msi == 0xffff)
    return nw_pm_error(pm, NW_PMI_MSI, msi & 0xffffu, -EIO);
  pm->msi = msi;
  if (first) { pm->command = *cmd; pm->bar = bar; }
  return 0;
}

int nw_wifi_pm_suspend(struct nw_wifi_pm *pm, uint32_t request, int (*valid)(uint32_t),
                       int (*retained)(struct nw_wifi_pm *), int preflight) {
  if (!valid(request)) return nw_pm_error(pm, NW_PMI_REQUEST, 0, -EBUSY);
  if (!retained(pm)) return -EIO;
  struct ath12k_base *ab = nw_pm_base(preflight);
  u32 cmd;
  if (!ab) return nw_pm_error(pm, NW_PMI_BASE, 0, -EBUSY);
  if (!nw_pm_online(ab)) return nw_pm_error(pm, NW_PMI_ONLINE, 0, -EBUSY);
  if (!preflight && !nw_wifi_radio_applied(0))
    return nw_pm_error(pm, NW_PMI_RADIO_OFF, 0, -EBUSY);
  if (!preflight && nw_mainline_pending()) return nw_pm_error(pm, NW_PMI_QUEUE, 0, -EBUSY);
  if (nw_pm_cfg(pm, preflight, &cmd)) return -EIO;
  if (!(cmd & 4u) || cmd != pm->command) return nw_pm_error(pm, NW_PMI_CMD, cmd, -EIO);
  if (!(pm->msi & PCI_MSI_FLAGS_ENABLE)) return nw_pm_error(pm, NW_PMI_MSI, pm->msi, -EIO);
  if (!valid(request)) return nw_pm_error(pm, NW_PMI_REQUEST, 0, -EBUSY);
  // Only the second pass, after a confirmed radio-off vote, may touch HIF.
  if (preflight) return 0;
  int rc = ath12k_core_suspend(ab);
  if (rc) return nw_pm_error(pm, NW_PMI_TX, 0, rc);
  pm->steps |= NW_PM_TX;
  if (!valid(request)) return nw_pm_error(pm, NW_PMI_REQUEST, 0, -EBUSY);
  if (ab != nw_pm_base(false) || !nw_pm_online(ab)) return nw_pm_error(pm, NW_PMI_ONLINE, 1, -EBUSY);
  if (nw_mainline_pending() || atomic_read(&ath12k_pci_priv(ab)->mhi_ctrl->pending_pkts))
    return nw_pm_error(pm, NW_PMI_QUEUE, 1, -EBUSY);
  rc = nw_qrtr_mhi_pause();
  if (rc) return nw_pm_error(pm, NW_PMI_IPCR_DOWN, 0, rc);
  pm->steps |= NW_PM_IPCR_OFF;
  if (!valid(request)) return nw_pm_error(pm, NW_PMI_REQUEST, 0, -EBUSY);
  if (ab != nw_pm_base(false) || !nw_pm_online(ab)) return nw_pm_error(pm, NW_PMI_ONLINE, 2, -EBUSY);
  rc = ath12k_core_suspend_late(ab);  /* HIF power-down with MHI KEEP_DEV */
  if (rc) return nw_pm_error(pm, NW_PMI_LATE, 0, rc);
  pm->steps |= NW_PM_HIF_OFF;
  if (!nw_pm_stopped(ab)) return nw_pm_error(pm, NW_PMI_STOPPED, 0, -EIO);
  pm->steps |= NW_PM_STOPPED;
  /* Expire remote services so a fresh NEW_SERVER can trigger QMI FW_READY. */
  nw_qrtr_endpoint_down();
  if (!valid(request)) return nw_pm_error(pm, NW_PMI_REQUEST, 0, -EBUSY);
  if (!retained(pm) || nw_pm_cfg(pm, false, &cmd) || (pm->msi & PCI_MSI_FLAGS_ENABLE) ||
      cmd != pm->command || nw_board->cfg_write(PCI_COMMAND, 4, cmd & ~4u))
    return nw_pm_error(pm, NW_PMI_BME_OFF, 1, -EIO);
  if (!retained(pm) || nw_pm_cfg(pm, false, &cmd) || cmd != (pm->command & ~4u))
    return nw_pm_error(pm, NW_PMI_BME_OFF, 2, -EIO);
  pm->steps |= NW_PM_BME_OFF;
  for (unsigned i = 0; i < 50; i++) {
    /* PCIe Device Status, Transactions Pending. */
    if (!retained(pm) || nw_board->cfg_read(0x8000000a, 2, &pm->pending) || pm->pending == 0xffff)
      return nw_pm_error(pm, NW_PMI_PENDING, 1, -EIO);
    if (!(pm->pending & 0x20u)) return valid(request) ? 0 : nw_pm_error(pm, NW_PMI_REQUEST, 0, -EBUSY);
    lx_idle(1);
  }
  return nw_pm_error(pm, NW_PMI_PENDING, 2, -ETIMEDOUT);
}

static int nw_pm_restart(struct nw_wifi_pm *pm, int (*retained)(struct nw_wifi_pm *)) {
  if (!(pm->steps & NW_PM_TX)) return 0;
  struct ath12k_base *ab = nw_pm_base(false);
  if (!ab) return nw_pm_error(pm, NW_PMI_BASE, 0, -ENODEV);
  int rc;
  u32 cmd;
  if (pm->steps & NW_PM_HIF_OFF) {
    /* A void MHI shutdown can fail. Never reinitialize an ambiguous device. */
    if (!(pm->steps & NW_PM_STOPPED) || !nw_pm_stopped(ab) ||
        nw_pm_cfg(pm, false, &cmd) || (pm->msi & PCI_MSI_FLAGS_ENABLE) ||
        (cmd & ~4u) != (pm->command & ~4u)) return nw_pm_error(pm, NW_PMI_STOPPED, 1, -EIO);
    if ((pm->steps & NW_PM_BME_OFF) && (cmd & 4u)) return nw_pm_error(pm, NW_PMI_BME_ON, 1, -EIO);
    u32 pending;
    if (nw_board->cfg_read(0x8000000a, 2, &pending) || (pending & 0x20u))
      return nw_pm_error(pm, NW_PMI_PENDING, 1, -EIO);
    if (!(cmd & 4u) && nw_board->cfg_write(PCI_COMMAND, 4, pm->command))
      return nw_pm_error(pm, NW_PMI_BME_ON, 2, -EIO);
    if (!retained(pm) || nw_pm_cfg(pm, false, &cmd) || cmd != pm->command)
      return nw_pm_error(pm, NW_PMI_BME_ON, 3, -EIO);
    pm->steps |= NW_PM_BME_ON;
    rc = ath12k_core_resume_early(ab);
    if (rc) return nw_pm_error(pm, NW_PMI_EARLY, 0, rc);
    pm->steps |= NW_PM_HIF_ON;
  }
  if (pm->steps & NW_PM_IPCR_OFF) {
    rc = nw_qrtr_mhi_restart();
    if (rc) return nw_pm_error(pm, NW_PMI_IPCR_UP, 0, rc);
    pm->steps |= NW_PM_IPCR_ON;
  }
  /* The original completion wait runs lx_pump, servicing MHI and QMI. */
  rc = ath12k_core_resume(ab);
  if (rc) return nw_pm_error(pm, NW_PMI_FW, 0, rc);
  pm->steps |= NW_PM_RESTARTED;
  if (ab != nw_pm_base(false) || !nw_pm_online(ab) || !retained(pm) || nw_pm_cfg(pm, false, &cmd) ||
      cmd != pm->command || !(pm->msi & PCI_MSI_FLAGS_ENABLE))
    return nw_pm_error(pm, NW_PMI_RESTORED, 0, -EIO);
  pm->steps |= NW_PM_RESTORED;
  return 0;
}

int nw_wifi_pm_resume(struct nw_wifi_pm *pm, int (*retained)(struct nw_wifi_pm *)) {
  if (!retained(pm)) return -EIO;
  int rc = nw_pm_restart(pm, retained);
  if (!rc || !(pm->steps & NW_PM_STOPPED)) return rc;
  /* The root and mappings may have been lost during firmware restart.
   * Check again before CFG0. Leave all mappings and buffers pinned.
   * Do not assume an attempted BME write succeeded or failed. */
  u32 cmd;
  if (retained(pm) && !nw_pm_cfg(pm, false, &cmd) &&
      (cmd & ~4u) == (pm->command & ~4u)) {
    if (cmd & 4u) {
      if (nw_board->cfg_write(PCI_COMMAND, 4, cmd & ~4u) || !retained(pm) ||
          nw_pm_cfg(pm, false, &cmd)) return rc;
    }
    if (cmd == (pm->command & ~4u)) pm->steps |= NW_PM_FENCED;
  }
  return rc;
}
#endif
