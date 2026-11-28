/* XOR2Chunk can restore its append position from serialized bytes. */
static STATUS compress_resumed(const SAMPLE *samples, size_t count, size_t split,
                               BUFFER *out, size_t *prefix_size) {
    ENCODER *writer = NULL, *resumed = NULL;
    BUFFER prefix = {0};
    STATUS status = ENCODER_CREATE(count, &writer);
    if (!status) status = ENCODER_APPEND(writer, samples, split);
    if (!status) status = ENCODER_SNAPSHOT(writer, &prefix);
    ENCODER_DESTROY(writer);
    if (!status) status = ENCODER_CREATE(count, &resumed);
    if (!status) status = ENCODER_RESUME(resumed, prefix.data, prefix.size);
    if (!status) status = ENCODER_APPEND(resumed, samples + split, count - split);
    if (!status) status = ENCODER_FINISH(resumed, out);
    if (!status) *prefix_size = prefix.size;
    RELEASE(prefix.data);
    ENCODER_DESTROY(resumed);
    return status;
}
