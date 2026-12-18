/* Run two trusted pipeline JSON files using libffir and the linked libav libraries. */
#include "ffir.h"
#include <inttypes.h>
#include <stdio.h>

static int run_pass(const char *path)
{
    char error[512] = {0};
    ffir_pipeline *job = ffir_parse_file(path, error, sizeof(error));
    if (!job) {
        fprintf(stderr, "%s: %s\n", path, error);
        return 1;
    }
    if (ffir_validate(job, 1, error, sizeof(error)) != FFIR_OK) {
        fprintf(stderr, "%s: %s\n", path, error);
        ffir_free(job);
        return 1;
    }

    ffir_run_opts options = {0};
    ffir_receipt result = ffir_run_libav(job, &options);
    ffir_free(job);
    if (!result.ok) {
        fprintf(stderr, "%s: %s\n", path, result.error);
        return 1;
    }
    printf("%s: %" PRId64 " frames encoded\n", path, result.frames_encoded);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc != 3) {
        fprintf(stderr, "Usage: %s palette.json encode.json\n", argv[0]);
        return 2;
    }
    /* Wait for the PNG to be finalized before opening it as the second input. */
    if (run_pass(argv[1]))
        return 1;
    return run_pass(argv[2]);
}
