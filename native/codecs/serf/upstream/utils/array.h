#ifndef SERF_ARRAY_H
#define SERF_ARRAY_H

#include <algorithm>
#include <initializer_list>
#include <memory>
#include <utility>
#include <vector>

template<typename T>
class Array {
 public:
  Array<T>() = default;

  explicit Array<T>(int length) : length_(length) {
    data_ = std::make_unique<T[]>(length_);
  }

  explicit Array<T>(const std::vector<T> &vec) : length_(vec.size()) {
    data_ = std::make_unique<T[]>(length_);
    std::copy(vec.begin(), vec.end(), begin());
  }

  Array<T>(std::initializer_list<T> list) : length_(list.size()) {
    data_ = std::make_unique<T[]>(length_);
    std::copy(list.begin(), list.end(), begin());
  }

  Array<T>(const Array<T> &other) : length_(other.length_) {
    data_ = std::make_unique<T[]>(length_);
    std::copy(other.begin(), other.end(), begin());
  }

  Array(Array<T> &&other) noexcept
      : length_(std::exchange(other.length_, 0)), data_(std::move(other.data_)) {}

  Array<T> &operator=(Array<T> &&other) noexcept {
    if (this != &other) {
      data_ = std::move(other.data_);
      length_ = std::exchange(other.length_, 0);
    }
    return *this;
  }

  Array<T> &operator=(const Array<T> &right) {
    if (this == &right) return *this;
    length_ = right.length_;
    data_ = std::make_unique<T[]>(right.length_);
    std::copy(right.begin(), right.end(), begin());
    return *this;
  }

  void Swap(Array<T> &other) noexcept {
    data_.swap(other.data_);
    std::swap(length_, other.length_);
  }

  T &operator[](int index) const {
    return data_[index];
  }

  T *begin() const {
    return data_.get();
  }

  T *end() const {
    return length_ ? data_.get() + length_ : data_.get();
  }

  int length() const {
    return length_;
  }

 private:
  int length_ = 0;
  std::unique_ptr<T[]> data_ = nullptr;
};

#endif  // SERF_ARRAY_H
