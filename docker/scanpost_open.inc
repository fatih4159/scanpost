/* Included inside brscan OpenDevice, after the network branch. */
{
    unsigned char reply[BREQ_GET_LENGTH] = {0};
    for (i = 0; i < RETRY_CNT; ++i) {
        rc = usb_control_msg(hScanner->usb, BREQ_TYPE, BREQ_GET_OPEN,
                             BCOMMAND_SCANNER, 0, (char *)reply, sizeof reply, 2000);
        if (rc < 0) {
            if (i + 1 < RETRY_CNT) continue;
            fprintf(stderr, "scanpost: GET_OPEN USB error %d (%s)\n", rc, usb_strerror());
            return FALSE;
        }
        if (rc != BREQ_GET_LENGTH) {
            fprintf(stderr, "scanpost: GET_OPEN short response (%d/5 bytes)\n", rc);
            return FALSE;
        }
        nValue = reply[3] | (reply[4] << 8);
        if (reply[0] == BREQ_GET_LENGTH && reply[1] == BDESC_TYPE &&
            reply[2] == BREQ_GET_OPEN) {
            if (nValue == BCOMMAND_SCANNER) break;
            if (nValue == (BCOMMAND_RETURN | BCOMMAND_SCANNER) && i + 1 < RETRY_CNT) {
                usleep(300000);
                continue;
            }
        }
        fprintf(stderr, "scanpost: GET_OPEN rejected (%02x %02x %02x %02x %02x)\n",
                reply[0], reply[1], reply[2], reply[3], reply[4]);
        return FALSE;
    }
}
