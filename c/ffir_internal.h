#ifndef FFIR_INTERNAL_H
#define FFIR_INTERNAL_H

#include "ffir.h"
#include "ffir_json.h"

struct ffir_pipeline {
    ffj_val *root;
    int has_escape_hatch;
};

int ffir_input_index(const ffir_pipeline *p, const char *input_id);
const char *ffir_guess_muxer(const ffj_val *out_obj);
int ffir_build_graph_spec(const ffir_pipeline *p, const ffj_val *graph_obj, char *buf, size_t cap,
                          char *err, size_t err_cap);
int ffir_parse_time_us(const char *s, int64_t *out_us);

#endif
