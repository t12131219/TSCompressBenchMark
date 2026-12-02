/*
 * Copyright 2026, Oak Ridge National Laboratory.
 * MGARD-X: MultiGrid Adaptive Reduction of Data Portable across GPUs and CPUs
 * Author: Jieyang Chen (jieyang@uoregon.edu)
 * Date: September 21, 2026
 */

#include <cstdlib>
#include <limits>

#include "mgard-x/Config/Config.h"


namespace mgard_x {

Config::Config() {
  dev_type = device_type::AUTO;
  dev_id = 0;
  compressor = compressor_type::MGARD;
  domain_decomposition_mode = domain_decomposition_mode_type::Auto;
  domain_decomposition_block_size = std::vector<SIZE>();
  decomposition = decomposition_type::MultiDim;
  estimate_outlier_ratio = 1.0;
  huff_dict_size = 8192;
  huff_block_size = 1024;
  block_delta_block_size = 256;
  block_delta_mode = block_delta_mode_type::Delta;
  lz4_block_size = 1 << 15;
  zstd_compress_level = 3;
  normalize_coordinates = true;
  lossless = lossless_type::Huffman;
  log_level = log::ERR;
  auto_pin_host_buffers = true;
  max_memory_footprint = std::numeric_limits<SIZE>::max(); // no limit
  total_num_bitplanes = 32;
  mdr_adaptive_resolution = false;
  adjust_shape = false;
  compress_with_dryrun = false;
  num_local_refactoring_level = 1;
  num_global_refactoring_level = 3;
  enable_roi = false;
  projection_mode = compression_projection_mode_type::Auto;
  auto_cache_release = false;
  cpu_mode = cpu_parallelization_mode::INTER_BLOCK;
  mdr_qoi_mode = false;
  mdr_qoi_num_variables = 3;
  fuse_decompose_quantize = true;
  fuse_dequantize_recompose = true;
}

void Config::apply() { log::level = log_level; }

} // namespace mgard_x
