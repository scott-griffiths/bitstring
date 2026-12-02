#!/usr/bin/env python
import pytest
import sys
import bitstring
import array
import os
from bitstring import Array, Bits, BitArray
import copy
import itertools
import io
import operator
from bitstring.dtypes import Dtype
import re

sys.path.insert(0, '..')


THIS_DIR = os.path.dirname(os.path.abspath(__file__))

def remove_unprintable(s: str) -> str:
    colour_escape = re.compile(r'(?:\x1B[@-_])[0-?]*[ -/]*[@-~]')
    return colour_escape.sub('', s)

class TestCreation:

    def test_creation_from_int(self):
        a = Array.from_zeros('u12', 20)
        assert len(a) == 20
        assert a[19] == 0
        with pytest.raises(IndexError):
            _ = a[20]
        with pytest.raises(TypeError, match="from_zeros"):
            _ = Array('u12', 20)
        with pytest.raises(ValueError):
            _ = Array.from_zeros('u12', -1)

    def test_creation_from_int_list(self):
        a = Array('i4', [-3, -2, -1, 0, 7])
        assert len(a) == 5
        assert a[2] == -1
        assert a[-1] == 7

    def test_creation_from_bytes_explicit(self):
        a = Array('hex:8')
        a.data.bytes = b'ABCD'
        assert a[0] == '41'
        assert a[1] == '42'
        assert a[2] == '43'
        assert a[3] == '44'

    def test_creation_from_bits_format(self):
        a = Bits('0x000102030405')
        with pytest.raises(TypeError, match="from_bytes"):
            _ = Array('bits:8', a)
        b = Array('bits:8')
        b.data += a
        c = Array('bits:8', [Bits('0x00'), Bits('0x01'), Bits('0x02'), Bits('0x03'), Bits('0x04'), Bits('0x05')])
        assert b.equals(c)

    def test_creation_from_float8(self):
        a = Array('p4binary')
        a.data.bytes = b'\x7f\x00'
        assert a[0] == float('inf')
        assert a[1] == 0.0
        b = Array('p4binary', [100000, -0.0])
        assert a.equals(b)

    def test_creation_from_multiple(self):
        with pytest.raises(ValueError):
            _ = Array('2*float16')

    def test_changing_fmt(self):
        d = Dtype('u', 8)
        a = Array(d, [255]*100)
        assert len(a) == 100
        a.dtype = Dtype('int', 4)
        assert len(a) == 200
        assert a.count(-1) == 200
        a.append(5)
        assert len(a) == 201
        assert a.count(-1) == 200

        a = Array('>d', [0, 0, 1])
        with pytest.raises(ValueError):
            a.dtype = 'se'
        assert a[-1] == 1.0
        assert a.dtype == Dtype('float64')

    def test_changing_format_with_trailing_bits(self):
        a = Array.from_zeros('bool', 803)
        assert len(a) == 803
        a.dtype = '>e'
        assert len(a) == 803 // 16
        b = Array('>f', [0])
        b.dtype = 'i3'
        assert b.tolist() == [0]*10

    def test_creation_with_trailing_bits(self):
        a = Array('bool', trailing_bits='0xf')
        assert a.data == '0b1111'
        assert len(a) == 4

        b = Array('bin:3', ['111', '000', '111'])
        assert len(b) == 3
        assert b.data == '0b111000111'
        b.dtype = 'hex4'
        assert len(b) == 2
        with pytest.raises(ValueError):
            b.append('f')
        del b.data[0]
        b.append('f')
        assert len(b) == 3

        c = Array('>e', trailing_bits='0x0000, 0b1')
        assert c[0] == 0.0
        assert c.tolist() == [0.0]

    def test_creation_with_array_code(self):
        a = Array('<f')
        assert a.itemsize == 32

    def test_creation_from_bytes(self):
        with pytest.raises(TypeError, match="from_bytes"):
            _ = Array('u8', b'ABC')
        a = Array.from_bytes('u8', b'ABC')
        assert len(a) == 3
        assert a[0] == 65
        assert not a.trailing_bits

    def test_creation_from_bytearray(self):
        a = Array.from_bytes('u7', bytearray(range(70)))
        assert len(a) == 80
        assert not a.trailing_bits

    def test_creation_from_memoryview(self):
        x = b'1234567890'
        m = memoryview(x[2:5])
        assert m == b'345'
        a = Array.from_bytes('u8', m)
        assert a.tolist() == [ord('3'), ord('4'), ord('5')]

    def test_creation_from_bits(self):
        a = bitstring.pack('20*i19', *range(-10, 10))
        b = Array('i19')
        b.data += a
        assert b.tolist() == list(range(-10, 10))

    def test_creation_from_array_array(self):
        a = array.array('H', [10, 20, 30, 40])
        native_u16 = 'ule16' if sys.byteorder == 'little' else 'ube16'
        b = Array(native_u16, a)
        assert a.tolist() == b.tolist()
        assert a.tobytes() == b.tobytes()
        with pytest.raises(ValueError):
            _ = Array('float16', a)

    @pytest.mark.parametrize('dtype,n', [('u8', 5), ('u5', 5), ('u16', 3), ('bytes2', 3)])
    @pytest.mark.parametrize('chunk_size', [1, 2, 3])
    def test_from_file_collects_short_reads(self, dtype, n, chunk_size):
        class ChunkedFile(io.BytesIO):
            def read(self, size=-1):
                return super().read(min(size, chunk_size) if size >= 0 else size)

        data = bytes(range(16))
        source = ChunkedFile(data)
        expected = Array.from_bytes(dtype, data)[:n]
        result = Array.from_file(dtype, source, n=n)
        assert result.equals(expected)
        assert source.tell() == (n * result.itemsize + 7) // 8

    def test_from_file_short_reads_and_true_eof(self):
        class ChunkedFile(io.BytesIO):
            def read(self, size=-1):
                return super().read(min(size, 1) if size >= 0 else size)

        with pytest.raises(EOFError, match='Only 2 items were available, not the 3 items requested'):
            Array.from_file('u8', ChunkedFile(b'AB'), n=3)
        source = ChunkedFile(b'AB')
        assert len(Array.from_file('u8', source, n=0)) == 0
        assert source.tell() == 0
        assert Array.from_file('u8', source).to_list() == [65, 66]

    def test_creation_from_file(self):
        filename = os.path.join(THIS_DIR, 'test.m1v')
        with open(filename, 'rb') as f:
            with pytest.raises(TypeError, match="from_file"):
                _ = Array('uint8', f)
            a = Array.from_file('uint8', f)
            assert a[0:4].tobytes() == b'\x00\x00\x01\xb3'
        # Also works directly from a file path.
        b = Array.from_file('uint8', filename)
        assert b[0:4].tobytes() == b'\x00\x00\x01\xb3'

    def test_from_file_honours_position_and_item_count(self, tmp_path):
        filename = tmp_path / 'items.bin'
        filename.write_bytes(bytes(range(10)))
        with open(filename, 'rb') as f:
            f.seek(2)
            a = Array.from_file('u8', f, 3)
        assert a.to_list() == [2, 3, 4]
        with open(filename, 'rb') as f:
            with pytest.raises(ValueError):
                _ = Array.from_file('u8', f, -1)
        with open(filename, 'rb') as f:
            with pytest.raises(EOFError):
                _ = Array.from_file('u8', f, 11)

    def test_from_file_old_instance_call_raises(self, tmp_path):
        filename = tmp_path / 'old_style.bin'
        filename.write_bytes(b'\x01\x02')
        a = Array('u8')
        with open(filename, 'rb') as f:
            with pytest.raises(TypeError, match="source"):
                a.from_file(f)
            with pytest.raises(TypeError, match="dtype"):
                a.from_file(f, 2)
        assert not hasattr(a, 'fromfile')

    def test_different_type_codes(self):
        a = Array('>H', [10, 20])
        assert a.data.unpack('2*uint16') == a.tolist()
        a = Array('<h', [-10, 20])
        assert a.data.unpack('2*ile16') == a.tolist()
        a = Array('<e', [0.25, -1000])
        assert a.data.unpack('2*fle16') == a.tolist()

    def test_format_changes(self):
        a = Array('uint8', [5, 4, 3])
        with pytest.raises(ValueError):
            a.dtype = 'ue3'
        b = a[:]
        b.dtype = 'int8'
        assert a.tolist() == b.tolist()
        assert not a.equals(b)
        with pytest.raises(ValueError):
            b.dtype = 'hello_everyone'
        with pytest.raises(ValueError):
            b.dtype = 'float'
        with pytest.raises(ValueError):
            b.dtype = 'ule12'
            _ = b[0]
        with pytest.raises(ValueError):
            b.dtype = 'float17'


class TestArrayMethods:

    def test_count(self):
        a = Array('u9', [0, 4, 3, 2, 3, 4, 2, 3, 2, 1, 2, 11, 2, 1])
        assert a.count(0) == 1
        assert a.count(-1) == 0
        assert a.count(2) == 5

    def test_count_nan(self):
        a = Array('uint8', [0, 10, 128, 128, 4, 2, 1])
        a.dtype = 'p3binary'
        assert a.count(float('nan')) == 2

    def test_count_integers_too_large_for_float(self):
        big = 2 ** 1500
        a = Array('i2048', [big, -big, big, 7])
        assert a.count(big) == 2
        assert a.count(-big) == 1
        assert a.count(float('nan')) == 0
        assert Array('f64', [1.0, float('nan')]).count(big) == 0

    def test_count_non_numeric_values(self):
        a = Array('hex4', ['f', '0', 'f'])
        assert a.count('f') == 2

        b = Array('bits4', [Bits('0xf'), Bits('0x0'), Bits('0xf')])
        assert b.count(Bits('0xf')) == 2

    def test_from_bytes(self):
        a = Array('i16')
        assert len(a) == 0
        a.data += bytearray([0, 0, 0, 55])
        assert len(a) == 2
        assert a[0] == 0
        assert a[1] == 55
        a.data += b'\x01\x00'
        assert len(a) == 3
        assert a[-1] == 256
        a.data += bytearray()
        assert len(a) == 3

    def test_equals(self):
        a = Array('hex:40')
        b = Array('hex40')
        assert a.equals(b)
        c = Array('bin:40')
        assert not a.equals(c)
        v = ['1234567890']
        a.extend(v)
        b.extend(v)
        assert a.equals(b)
        b.extend(v)
        assert not a.equals(b)

        a = Array('uint20', [16, 32, 64, 128])
        b = Array('uint10', [0, 16, 0, 32, 0, 64, 0, 128])
        assert not b.equals(a)
        b.dtype = 'u20'
        assert a.equals(b)
        a.data += '0b1'
        assert not a.equals(b)
        b.data += '0b1'
        assert a.equals(b)

        c = Array('uint8', [1, 2])
        assert not c.equals('hello')
        assert not c.equals(array.array('B', [1, 3]))

    def test_equals_with_trailing_bits(self):
        a = Array('hex4', ['a', 'b', 'c', 'd', 'e', 'f'])
        c = Array('hex4')
        c.data = BitArray('0xabcdef, 0b11')
        assert a.tolist() == c.tolist()
        assert not a.equals(c)
        a.data.append('0b11')
        assert a.tolist() == c.tolist()
        assert a.equals(c)

    def test_setting(self):
        a = Array('bool')
        a.data += b'\x00'
        a[0] = 1
        assert a[0] is True

        b = Array('hex12')
        with pytest.raises(ValueError):
            b.append('12')
        b.append('123')
        with pytest.raises(ValueError):
            b.extend(['3456'])
        b.extend(['345'])
        assert b.tolist() == ['123', '345']
        with pytest.raises(ValueError):
            b[0] = 'abcd'
        with pytest.raises(ValueError):
            b[0] = 12
        with pytest.raises(ValueError):
            b[0] = Bits('0xfff')
        b[0] = 'fff'
        assert b.data.hex == 'fff345'

    def test_setting_from_iterable(self):
        a = Array('uint99', range(100))
        x = itertools.chain([1, 2, 3], [4, 5])
        a[10:15] = x
        assert a[10:15].tolist() == list(range(1, 6))
        x = itertools.chain([1, 2, 3], [4, 5])
        a[50:60:2] = x
        assert a[50:60:2].tolist() == list(range(1, 6))

    @pytest.mark.parametrize('dtype, values', [
        ('bits8', [Bits('0x01'), Bits('0x23'), Bits('0x45'), Bits('0x67')]),
        ('u8', [1, 0x23, 0x45, 0x67]),
    ])
    @pytest.mark.parametrize('shared_data', [False, True])
    @pytest.mark.parametrize('trailing_bits', ['', '0b101'])
    def test_extended_slice_assignment_from_shared_array(self, dtype, values, shared_data, trailing_bits):
        a = Array(dtype, values, trailing_bits=trailing_bits)
        source = a
        if shared_data:
            source = Array(dtype)
            source.data = a.data

        if trailing_bits:
            # A source with trailing bits is refused, even when it is the Array itself.
            with pytest.raises(ValueError, match='trailing bits'):
                a[::-1] = source
            assert a.to_list() == values
        else:
            a[::-1] = source
            assert a.to_list() == values[::-1]
        assert a.trailing_bits == Bits(trailing_bits)

    def test_equivalence(self):
        native_f32 = 'fle32' if sys.byteorder == 'little' else 'f32'
        native_f16 = 'fle16' if sys.byteorder == 'little' else 'f16'
        a = Array(native_f32, [54.2, -998, 411.9])
        b = Array(native_f32)
        b.extend(a.tolist())
        assert a.data == b.data

        b = array.array('f', [54.2, -998, 411.9])
        assert a.equals(b)
        a.dtype = 'bool'
        assert not a.equals(b)
        a.dtype = native_f16
        assert not a.equals(b)
        a.dtype = native_f32
        a.data += '0x0'
        assert not a.equals(b)
        a.data += '0x0000000'
        assert not a.equals(b)
        b.append(0.0)
        assert a.equals(b)

    def test_equals_array_array_compares_dtype_and_bits(self):
        native_u16 = 'ule16' if sys.byteorder == 'little' else 'ube16'
        other_u16 = 'ube16' if sys.byteorder == 'little' else 'ule16'
        native_f64 = 'fle64' if sys.byteorder == 'little' else 'f64'
        assert Array(native_u16, [1, 2]).equals(array.array('H', [1, 2]))
        assert not Array(other_u16, [1, 2]).equals(array.array('H', [1, 2]))
        assert not Array('u8', [1, 2]).equals(array.array('b', [1, 2]))
        assert not Array('u16', [1]).equals(array.array('B', [0, 1]))
        assert not Array('u32', [97]).equals(array.array('w' if sys.version_info >= (3, 13) else 'u', 'a'))
        assert not Array(native_f64, [-0.0]).equals(array.array('d', [0.0]))
        assert Array(native_f64, [float('nan')]).equals(array.array('d', [float('nan')]))

    def test_extend_from_array_with_trailing_bits_raises(self):
        source = Array('u8', [1, 2], trailing_bits='0b101')
        a = Array('u8', [9])
        with pytest.raises(ValueError, match='trailing bits'):
            a.extend(source)
        assert a.equals(Array('u8', [9]))
        a.extend(source[:])
        assert a.equals(Array('u8', [9, 1, 2]))
        # Constructing from an Array is a copy, so it keeps them.
        assert Array('u8', source).trailing_bits == '0b101'

    @pytest.mark.parametrize('key', [slice(0, 1), slice(0, 2), slice(None, None, 2)])
    def test_slice_assignment_from_array_with_trailing_bits_raises(self, key):
        source = Array('u8', [1, 2], trailing_bits='0b101')
        a = Array('u8', [9, 9, 9, 9])
        with pytest.raises(ValueError, match='trailing bits'):
            a[key] = source
        assert a.equals(Array('u8', [9, 9, 9, 9]))
        expected = [9, 9, 9, 9]
        expected[key] = [1, 2]
        a[key] = source[:]
        assert a.to_list() == expected

    def test_extend(self):
        a = Array('uint:3', (1, 2, 3))
        a.extend([4, 5, 6])
        assert a.tolist() == [1, 2, 3, 4, 5, 6]
        a.extend([])
        assert a.tolist() == [1, 2, 3, 4, 5, 6]
        a.extend(a)
        assert a.tolist() == [1, 2, 3, 4, 5, 6, 1, 2, 3, 4, 5, 6]
        b = Array('int:3', [0])
        with pytest.raises(TypeError):
            a.extend(b)
        del a.data[0]
        with pytest.raises(ValueError):
            a.extend([1, 0])
        del a.data[-2:]
        with pytest.raises(TypeError):
            a.extend('uint:3=3')  # Can't extend with a str even though it's iterable

    def test_extend_with_mixed_classes(self):
        a = Array('uint8', [1, 2, 3])
        b = array.array('B', [4, 5, 6])
        ap = Array('uint8', a[:])
        bp = array.array('B', b[:])
        a.extend(b)
        bp.extend(ap)
        assert a.tolist() == [1, 2, 3, 4, 5, 6]
        assert bp.tolist() == [4, 5, 6, 1, 2, 3]

        a.dtype = 'int8'
        ap = Array('uint8', a.tolist())
        assert not a.equals(ap)
        assert a.tolist() == ap.tolist()

    def test_insert(self):
        a = Array('hex:12', ['abc', 'def'])
        assert a.data.hex == 'abcdef'
        a.insert(0, '000')
        assert a.data.hex == '000abcdef'
        a.insert(-1, '111')
        assert a[-1] == 'def'
        assert a[-2] == '111'
        a.data += '0b1'
        assert a[-1] == 'def'
        a.insert(1, '111')
        assert a.tolist() == ['000', '111', 'abc', '111', 'def']

        with pytest.raises(ValueError):
            a.insert(2, 'hello')
        with pytest.raises(ValueError):
            a.insert(2, 'ab')

    def test_pop(self):
        a = Array('oct:6', ['33', '21', '11', '76'])
        with pytest.raises(IndexError):
            _ = a.pop(4)
        assert len(a) == 4
        x = a.pop()
        assert len(a) == 3
        assert x == '76'
        with pytest.raises(IndexError):
            _ = a.pop(3)
        x = a.pop(2)
        assert x == '11'
        x = a.pop(0)
        assert x == '33'
        x = a.pop()
        assert x == '21'
        with pytest.raises(IndexError):
            _ = a.pop()

    def test_reverse(self):
        a = Array('int30', [])
        a.reverse()
        assert a.tolist() == []
        a.append(2)
        a.reverse()
        assert a.tolist() == [2]
        a.append(3)
        a.reverse()
        assert a.tolist() == [3, 2]
        a.data.clear()
        a.extend(list(range(1000)))
        a.reverse()
        assert a.tolist() == list(range(999, -1, -1))
        x = a.pop(0)
        assert x == 999
        a.reverse()
        assert a.tolist() == list(range(0, 999))
        a.data += '0b1'
        with pytest.raises(ValueError):
            a.reverse()

    def test_byteswap(self):
        a = Array('float16')
        a.byteswap()
        assert a.tolist() == []
        b = Array('uint17')
        with pytest.raises(ValueError):
            b.byteswap()
        a.extend([0.25, 104, -6])
        a.byteswap()
        assert a.data.unpack('3*fle16') == [0.25, 104, -6]
        a.byteswap()
        assert a.tolist() == [0.25, 104, -6]

    def test_to_file(self, tmp_path):
        filename = tmp_path / 'temp_bitstring_unit_testing_file'
        a = Array('uint5', [0, 1, 2, 3, 4, 5])
        with open(filename, 'wb') as f:
            a.to_file(f)
        with open(filename, 'rb') as f:
            b = Array.from_file('u5', f, 1)
        assert b.to_list() == [0]

    def test_old_conversion_method_names_still_work(self, tmp_path):
        a = Array('uint8', [1, 2])
        assert a.to_list() == a.tolist() == [1, 2]
        assert a.to_bytes() == a.tobytes() == b'\x01\x02'

        filename = tmp_path / 'array_alias.bin'
        with open(filename, 'wb') as f:
            a.tofile(f)
        with open(filename, 'rb') as f:
            b = Array.from_file('uint8', f)
        assert b.to_list() == [1, 2]

    def test_getting(self):
        a = Array('int17')
        with pytest.raises(IndexError):
            _ = a[0]
        a.extend([1, 2, 3, 4])
        assert a[:].equals(Array('i17', [1, 2, 3, 4]))
        assert a[:1].equals(Array('i17', [1]))
        assert a[1:3].equals(Array('i17', [2, 3]))
        assert a[-2:].equals(Array('i17', [3, 4]))
        assert a[::2].equals(Array('i17', [1, 3]))
        assert a[::-2].equals(Array('i17', [4, 2]))

    def test_more_setting(self):
        a = Array('i1', [0, -1, -1, 0, 0, -1, 0])
        a[0] = -1
        assert a[0] == -1
        a[0:3] = [0, 0]
        assert a.tolist() == [0, 0, 0, 0, -1, 0]
        b = Array('i20', a.tolist())
        with pytest.raises(TypeError):
            b[::2] = 9
        b[::2] = [9]*3
        assert b.tolist() == [9, 0, 9, 0, 9, 0]
        b[1:4] = a[-2:]
        assert b.tolist() == [9, -1, 0, 9, 0]

    def test_deleting(self):
        a = Array('u99', list(range(1000)))
        del a[::2]
        assert len(a) == 500
        del a[-100:]
        assert len(a) == 400
        assert a[:10].tolist() == [1, 3, 5, 7, 9, 11, 13, 15, 17, 19]
        with pytest.raises(IndexError):
            del a[len(a)]
        with pytest.raises(IndexError):
            del a[-len(a) - 1]

    def test_deleting_more_ranges(self):
        a = Array('uint:18', [1, 2, 3, 4, 5, 6])
        del a[3:1:-1]
        assert a.tolist() == [1, 2, 5, 6]


    def test_repr(self):
        a = Array('int5')
        b = eval(a.__repr__())
        assert a.equals(b)
        a.data += '0b11'

        b = eval(a.__repr__())
        assert a.equals(b)

        a.data += '0b000'
        b = eval(a.__repr__())
        assert a.equals(b)

        a.extend([1]*9)
        b = eval(a.__repr__())
        assert a.equals(b)

        a.dtype = 'float32'
        b = eval(a.__repr__())
        assert a.equals(b)

    def test_data_setter_requires_a_bitarray(self):
        # The Array needs its buffer to be mutable, so anything else is rejected rather
        # than silently leaving the Array in a state its own methods can't use.
        a = Array('u8', [1, 2, 3])
        a.data = BitArray('0xffee')
        assert a.to_list() == [255, 238]
        for bad in [Bits('0xff'), '0xff', b'\xff', bytearray(b'\xff'), 5, None]:
            with pytest.raises(TypeError):
                a.data = bad
        # Unchanged by the failed assignments.
        assert a.to_list() == [255, 238]

    def test_data_is_the_buffer_not_a_copy(self):
        a = Array('u8', [1, 2])
        a.data.append('0x03')
        assert a.to_list() == [1, 2, 3]
        a.data += '0x04'
        assert a.to_list() == [1, 2, 3, 4]

    def test_slots_reject_unknown_attributes(self):
        # 'dtype' and 'data' are easy to mistype, and a silent assignment would look
        # like it had worked while leaving the real attribute untouched.
        a = Array('u8', [1])
        for attribute in ['dtyp', 'dat', 'dtypes', 'anything']:
            with pytest.raises(AttributeError):
                setattr(a, attribute, 'u4')
        assert a.dtype == Dtype('u8')
        assert not hasattr(a, '__dict__')

    def test_slots_allow_the_real_attributes(self):
        a = Array('u8', [1, 2, 3])
        a.dtype = 'u4'
        assert a.to_list() == [0, 1, 0, 2, 0, 3]
        a.data = BitArray('0xff')
        assert a.to_list() == [15, 15]

    def test_pickling_without_a_dict(self):
        import pickle
        for a in [Array('u12', [1, 2, 3]),
                  Array(Dtype('e3m2mxfp'), [2.0, 4.0])]:
            b = pickle.loads(pickle.dumps(a))
            assert b.equals(a)
            # The unpicklable tibs dtype cache is rebuilt rather than restored.
            assert b._tibs_dtype is not None or a._tibs_dtype is None
        c = Array('u5', [1, 2])
        c.data += '0b11'
        d = pickle.loads(pickle.dumps(c))
        assert d.equals(c)
        assert d.trailing_bits == '0b11'

    def test_subclassing_is_unaffected(self):
        # A subclass without its own __slots__ still gets a __dict__.
        class MyArray(Array):
            pass
        a = MyArray('u8', [1, 2, 3])
        assert a.to_list() == [1, 2, 3]
        a.extra = 5
        assert a.extra == 5

    def test_repr_is_truncated_when_long(self):
        # Like a long Bits repr, a long Array repr is truncated rather than
        # rendering every element, so it stays usable at a REPL or in a debugger.
        a = Array('u8', [7] * 3000)
        r = repr(a)
        assert '...' in r
        assert r.endswith('# length=3000')
        assert len(r) < 500
        # The elements shown come from both ends.
        b = Array('u8', list(range(200)))
        r = repr(b)
        assert r.startswith("Array('u8', [0, 1, 2,")
        assert '197, 198, 199]' in r

    def test_repr_is_not_truncated_when_short(self):
        a = Array('u8', [7] * 100)
        r = repr(a)
        assert '...' not in r
        assert '# length' not in r
        assert eval(r).equals(a)

    def test_repr_truncation_keeps_trailing_bits(self):
        a = Array('u5', [1] * 200)
        a.data += '0b11'
        r = repr(a)
        assert '...' in r
        assert "trailing_bits=BitArray('0b11')" in r
        assert r.endswith('# length=200')

    def test__add__(self):
        a = Array('u8', [1, 2, 3])
        b = Array('u8', [3, 4])
        c = a[:]
        c.extend(b)
        assert a.equals(Array('u8', [1, 2, 3]))
        assert c.equals(Array('u8', [1, 2, 3, 3, 4]))
        d = a[:]
        d.extend([10, 11, 12])
        assert d.equals(Array('uint:8', [1, 2, 3, 10, 11, 12]))

    def test_native_struct_dtypes_removed(self):
        for dtype in ['=B', '@H']:
            with pytest.raises(ValueError, match='Native-endian struct formats'):
                _ = Array(dtype, [1])

    def test_byteswap_differs_from_bitarray_byteswap(self):
        # Same name, different method. Array.byteswap() takes no arguments and always
        # swaps every item; BitArray.byteswap() takes a pattern and returns a count.
        import inspect
        assert list(inspect.signature(Array.byteswap).parameters) == ['self']
        with pytest.raises(TypeError):
            Array('u32', [1]).byteswap(4)
        a = Array('u32', [100, 1, 999])
        assert a.byteswap() is None
        assert a.to_list() == [1677721600, 16777216, 3875733504]
        # The documented way to swap only part of an Array is through its data.
        b = Array('u32', [100, 1, 999])
        assert b.data.byteswap(4, start=0, end=32) == 1
        assert b.to_list() == [1677721600, 1, 999]

    def test_compact_codes_accepted_wherever_a_dtype_name_is(self):
        # A single compact code is another spelling of a name and length, so every
        # entry point that takes one takes the other.
        equivalent = Dtype('ibe16')
        assert Dtype('>h') == equivalent
        assert Array('>h', [-1]).dtype == equivalent
        assert Array('u8', [1, 2]).astype('>h').dtype == equivalent
        assert bitstring.pack('>h', -1) == '0xffff'
        assert Bits('0xffff').unpack('>h') == [-1]
        assert Bits.from_dtype('>h', -1) == '0xffff'
        assert Bits('>h=-1') == '0xffff'
        assert bitstring.Reader(Bits('0xffff')).read_value('>h') == -1
        assert bitstring.Reader(Bits('0xffff')).read_list('>h') == [-1]
        assert bitstring.Reader(Bits('0xffff')).read_array('>h', 1).to_list() == [-1]
        a = Array('u8', [1, 2])
        a.dtype = '>h'
        assert a.dtype == equivalent

    @pytest.mark.parametrize("code", ['>hh', '>z', 'h', '>'])
    def test_compact_codes_that_are_not_a_single_dtype(self, code):
        # Several codes at once, an unknown code, and a code without an endianness
        # character are all still rejected by Dtype.
        with pytest.raises(ValueError):
            Dtype(code)

    def test_l_and_i_codes_are_synonyms(self):
        # As in the struct module with standard sizes, which is what '<' and '>' select.
        assert Dtype('>l') == Dtype('>i') == Dtype('ibe32')
        assert Dtype('<L') == Dtype('<I') == Dtype('ule32')

    def test__contains__(self):
        a = Array('i9', [-1, 88, 3])
        assert 88 in a
        assert not 89 in a

    def test__copy__(self):
        a = Array('i4')
        a.data += '0x123451234561'
        b = copy.copy(a)
        assert a.equals(b)
        a.data += '0b1010'
        assert not a.equals(b)

    def test__iadd__(self):
        a = Array('uint999')
        a.extend([4])
        assert a.tolist() == [4]
        a += 5
        a.extend(a)
        assert a.tolist() == [9, 9]

    def test_float8_bug(self):
        a = Array('p3binary', [0.0, 1.5])
        b = Array('p4binary')
        b[:] = a[:]
        assert b[:].equals(Array('p4binary', [0.0, 1.5]))

    def test_pp(self):
        a = Array('bfloat', [-3, 1, 2])
        s = io.StringIO()
        a.pp('hex', stream=s)
        assert remove_unprintable(s.getvalue()) ==  "<Array fmt='hex', length=3, itemsize=16 bits, total data size=6 bytes> [\n" \
                                        " 0: c040 3f80 4000\n" \
                                        "]\n"
        a.data += '0b110'
        a.dtype='hex16'
        s = io.StringIO()
        a.pp(stream=s)
        assert remove_unprintable(s.getvalue()) ==  """<Array dtype='hex16', length=3, itemsize=16 bits, total data size=7 bytes> [
 0: c040 3f80 4000
] + trailing_bits = 0b110\n"""

    def test_pp_sep(self):
        a = Array('bfloat', [-3, 1, 2])
        s = io.StringIO()
        a.pp('hex', sep='_', stream=s)
        assert remove_unprintable(s.getvalue()) == "<Array fmt='hex', length=3, itemsize=16 bits, total data size=6 bytes> [\n" \
                                        " 0: c040_3f80_4000\n" \
                                        "]\n"
        s = io.StringIO()
        a.pp('hex', sep='', stream=s)
        assert remove_unprintable(s.getvalue()) == "<Array fmt='hex', length=3, itemsize=16 bits, total data size=6 bytes> [\n" \
                                        " 0: c0403f804000\n" \
                                        "]\n"

    @pytest.mark.parametrize("dtype, fmt, sep", [('u5', 'hex', ' '), ('u5', 'oct', ' '), ('u5', 'bytes', ' '),
                                                  ('bool', 'hex', ' '), ('bool', 'hex', '')])
    def test_pp_bad_format_raises_without_output(self, dtype, fmt, sep):
        # Like Bits.pp, the format should be checked before anything is written.
        a = Array(dtype, [1, 0, 1])
        s = io.StringIO()
        with pytest.raises(ValueError):
            a.pp(fmt, sep=sep, stream=s)
        assert s.getvalue() == ''

    def test_pp_signature_matches_bits(self):
        # The two pp() methods should stay positionally interchangeable.
        import inspect
        assert (list(inspect.signature(Array.pp).parameters) ==
                list(inspect.signature(bitstring.Bits.pp).parameters))

    def test_pp_color_option(self, monkeypatch):
        a = Array('uint8', [1, 2])

        monkeypatch.setenv("NO_COLOR", "1")
        s = io.StringIO()
        a.pp(stream=s)
        assert "\x1b[" not in s.getvalue()

        s = io.StringIO()
        a.pp(stream=s, color=True)
        assert "\x1b[" in s.getvalue()

        s = io.StringIO()
        a.pp(stream=s, color=False)
        assert "\x1b[" not in s.getvalue()

    def test_pp_uint(self):
        a = Array('uint32', [12, 100, 99])
        s = io.StringIO()
        a.pp(stream=s)
        assert remove_unprintable(s.getvalue()) == """<Array dtype='u32', length=3, itemsize=32 bits, total data size=12 bytes> [
 0:         12        100         99
]\n"""

    def test_pp_bits(self):
        a = Array.from_bytes('bits2', b'89')
        s = io.StringIO()
        a.pp(stream=s, width=0, show_offset=True)
        assert remove_unprintable(s.getvalue()) == """<Array dtype='bits2', length=8, itemsize=2 bits, total data size=2 bytes> [
 0: 0b00
 1: 0b11
 2: 0b10
 3: 0b00
 4: 0b00
 5: 0b11
 6: 0b10
 7: 0b01
]\n"""

    def test_pp_two_formats(self):
        a = Array.from_bytes('float16', bytearray(20))
        s = io.StringIO()
        a.pp(stream=s, fmt='p3binary, bin', show_offset=False)
        assert remove_unprintable(s.getvalue()) == """<Array fmt='p3binary, bin', length=20, itemsize=8 bits, total data size=20 bytes> [
                0.0                 0.0                 0.0                 0.0 : 00000000 00000000 00000000 00000000
                0.0                 0.0                 0.0                 0.0 : 00000000 00000000 00000000 00000000
                0.0                 0.0                 0.0                 0.0 : 00000000 00000000 00000000 00000000
                0.0                 0.0                 0.0                 0.0 : 00000000 00000000 00000000 00000000
                0.0                 0.0                 0.0                 0.0 : 00000000 00000000 00000000 00000000
]\n"""

    def test_pp_two_formats_no_length(self):
        a = Array.from_bytes('float16', bytearray(range(50, 56)))
        s = io.StringIO()
        a.pp(stream=s, fmt='u, bin')
        assert remove_unprintable(s.getvalue()) == """<Array fmt='u, bin', length=3, itemsize=16 bits, total data size=6 bytes> [
 0: 12851 13365 13879 : 0011001000110011 0011010000110101 0011011000110111
]\n"""


class TestArrayOperations:

    def test_in_place_add(self):
        a = Array('i7', [-9, 4, 0])
        a += 9
        assert a.tolist() == [0, 13, 9]
        assert len(a.data) == 21

    def test_add(self):
        a = Array('>d')
        a.extend([1.0, -2.0, 100.5])
        b = a + 2
        assert a.equals(Array('>d', [1.0, -2.0, 100.5]))
        assert b.equals(Array('>d', [3.0, 0.0, 102.5]))

    def test_sub(self):
        a = Array('uint44', [3, 7, 10])
        b = a - 3
        assert b.equals(Array('u44', [0, 4, 7]))
        with pytest.raises(ValueError):
            _ = a - 4

    def test_in_place_sub(self):
        a = Array('float16', [-9, -10.5])
        a -= -1.5
        assert a.tolist() == [-7.5, -9.0]

    def test_mul(self):
        a = Array('i21', [-5, -4, 0, 2, 100])
        b = a * 2
        assert b.tolist() == [-10, -8, 0, 4, 200]
        a = Array('int9', [-1, 0, 3])
        b = a * 2
        assert a.tolist() == [-1, 0, 3]
        assert b.tolist() == [-2, 0, 6]
        c = a * 2.5
        assert c.tolist() == [-2, 0, 7]

    def test_in_place_mul(self):
        a = Array('i21', [-5, -4, 0, 2, 100])
        a *= 0.5
        assert a.tolist() == [-2, -2, 0, 1, 50]

    def test_div(self):
        a = Array('i32', [-2, -1, 0, 1, 2])
        b = a // 2
        assert a.tolist() == [-2, -1, 0, 1, 2]
        assert b.tolist() == [-1, -1, 0, 0, 1]

    def test_in_place_div(self):
        a = Array('i10', [-4, -3, -2, -1, 0, 1, 2])
        a //= 2
        assert a.equals(Array('i10', [-2, -2, -1, -1, 0, 0, 1]))

    def test_true_div(self):
        a = Array('float16', [5, 10, -6])
        b = a / 4
        assert a.equals(Array('float16', [5.0, 10.0, -6.0]))
        assert b.equals(Array('float16', [1.25, 2.5, -1.5]))

    def test_in_place_true_div(self):
        a = Array('int71', [-4, -3, -2, -1, 0, 1, 2])
        a /= 2
        assert a.equals(Array('int71', [-2, -1, -1, 0, 0, 0, 1]))

    def test_and(self):
        a = Array('int16', [-1, 100, 9])
        with pytest.raises(TypeError):
            _ = a & 0
        b = a & '0x0001'
        assert b.tolist() == [1, 0, 1]
        b = a & '0xffff'
        assert b.dtype == Dtype('int16')
        assert b.tolist() == [-1, 100, 9]

    def test_in_place_and(self):
        a = Array('bool', [True, False, True])
        with pytest.raises(TypeError):
            a &= 0b1
        a = Array('uint10', a.tolist())
        a <<= 3
        assert a.tolist() == [8, 0, 8]
        a += 1
        assert a.tolist() == [9, 1, 9]
        with pytest.raises(ValueError):
            a &= '0b111'
        a &= '0b0000000111'
        assert a.data == '0b 0000000001 0000000001 0000000001'

    def test_or(self):
        a = Array('p4binary', [-4, 2.5, -9, 0.25])
        b = a | '0b10000000'
        assert a.tolist() == [-4,  2.5, -9,  0.25]
        assert b.tolist() == [-4, -2.5, -9, -0.25]

    def test_in_place_or(self):
        a = Array('hex:12')
        a.append('f0f')
        a.extend(['000', '111'])
        a |= '0x00f'
        assert a.tolist() == ['f0f', '00f', '11f']
        with pytest.raises(TypeError):
            a |= 12

    def test_xor(self):
        a = Array('hex8', ['00', 'ff', 'aa'])
        b = a ^ '0xff'
        assert a.tolist() == ['00', 'ff', 'aa']
        assert b.tolist() == ['ff', '00', '55']

    def test_in_place_xor(self):
        a = Array('u10', [0, 0xf, 0x1f])
        a ^= '0b00, 0x0f'

    def test_rshift(self):
        a = Array(dtype='u8')
        a.data = BitArray('0x00010206')
        b = a >> 1
        assert a.tolist() == [0, 1, 2, 6]
        assert b.tolist() == [0, 0, 1, 3]

        a = Array('i10', [-1, 0, -20, 10])
        b = a >> 1
        assert b.tolist() == [-1, 0, -10, 5]
        c = a >> 0
        assert c.tolist() == [-1, 0, -20, 10]
        with pytest.raises(ValueError):
            _ = a >> -1

    def test_in_place_rshift(self):
        a = Array('i8', [-8, -1, 0, 1, 100])
        a >>= 1
        assert a.tolist() == [-4, -1, 0, 0, 50]
        a >>= 100000
        assert a.tolist() == [-1, -1, 0, 0, 0]

    def test_lshift(self):
        a = Array('p3binary', [0.3, 1.2])
        with pytest.raises(TypeError):
            _ = a << 3
        a = Array('int16', [-2, -1, 0, 128])
        b = a << 4
        assert a.tolist() == [-2, -1, 0, 128]
        assert b.tolist() == [-32, -16, 0, 2048]
        with pytest.raises(ValueError):
            _ = a << 1000

    def test_in_place_lshift(self):
        a = Array('u11', [0, 5, 10, 1, 2, 3])
        a <<= 2
        assert a.tolist() == [0, 20, 40, 4, 8, 12]
        a <<= 0
        assert a.tolist() == [0, 20, 40, 4, 8, 12]
        with pytest.raises(ValueError):
            a <<= -1

    def test_neg(self):
        a = Array('i92', [-1, 1, 0, 100, -100])
        b = -a
        assert b.tolist() == [1, -1, 0, -100, 100]
        assert str(b.dtype) == 'i92'

    def test_abs(self):
        a = Array('float16', [-2.0, 0, -0, 100, -5.5])
        b = abs(a)
        assert b.equals(Array('float16', [2.0, 0, 0, 100, 5.5]))


class TestCreationFromBits:

    def test_appending_auto(self):
        a = Array('bits8')
        a.append('0xff')
        assert len(a) == 1
        assert a[0] == Bits('0xff')
        with pytest.raises(TypeError):
            a += 8
        a.append(Bits.from_zeros(8))
        assert a[:].equals(Array('bits:8', ['0b1111 1111', Bits('0x00')]))
        a.extend(['0b10101011'])
        assert a[-1].hex == 'ab'


class TestSameSizeArrayOperations:

    def test_adding_same_types(self):
        a = Array('u8', [1, 2, 3, 4])
        b = Array('u8', [5, 5, 5, 4])
        c = a + b
        assert c.tolist() == [6, 7, 8, 8]
        assert c.dtype == Dtype('uint8')

    def test_adding_different_types(self):
        a = Array('u8', [1, 2, 3, 4])
        b = Array('i6', [5, 5, 5, 4])
        c = a + b
        assert c.tolist() == [6, 7, 8, 8]
        assert c.dtype == Dtype('int6')
        d = Array('float16', [-10, 0, 5, 2])
        e = d + a
        assert e.tolist() == [-9.0, 2.0, 8.0, 6.0]
        assert e.dtype == Dtype('float16')
        e = a + d
        assert e.tolist() == [-9.0, 2.0, 8.0, 6.0]
        assert e.dtype == Dtype('float16')
        x1 = a[:]
        x2 = a[:]
        x1.dtype = 'p3binary'
        x2.dtype = 'p4binary'
        y = x1 + x2
        assert y.dtype == x1.dtype

    def test_adding_errors(self):
        a = Array('float16', [10, 100, 1000])
        b = Array('i3', [-1, 2])
        with pytest.raises(ValueError):
            _ = a + b
        b.append(0)
        c = a + b
        assert c.tolist() == [9, 102, 1000]
        a.dtype='hex16'
        with pytest.raises(ValueError):
            _ = a + b


class TestComparisonOperators:

    def test_less_than_with_scalar(self):
        a = Array('u16', [14, 16, 100, 2, 100])
        b = a < 80
        assert b.tolist() == [True, True, False, True, False]
        assert b.dtype == Dtype('bool')

    def test_less_than_with_array(self):
        a = Array('u16', [14, 16, 100, 2, 100])
        b = Array('bfloat', [1000, -54, 0.2, 55, 9])
        c = a < b
        assert c.tolist() == [True, False, False, True, False]
        assert c.dtype == Dtype('bool')

    def test_array_equals(self):
        a = Array('i12', [1, 2, -3, 4, -5, 6])
        b = Array('i12', [6, 5, 4, 3, 2, 1])
        assert abs(a).equals(b[::-1])
        assert (a == b).tolist() == [False, False, False, False, False, False]
        assert (a != b).tolist() == [True, True, True, True, True, True]
        with pytest.raises(ValueError):
            _ = a == b[:-1]
        with pytest.raises(ValueError):
            _ = a == [1, 2, 3]
        with pytest.raises(ValueError):
            _ = [1, 2, 3] == a
        with pytest.raises(ValueError):
            _ = a == [1, 2, 3, 4, 5, 6, 7]

    def test_equals_promotes_between_dtypes(self):
        # == and != compare values, as the ordering operators already do.
        a = Array('u8', [1, 2, 3])
        assert (a == Array('i8', [1, 0, 3])).tolist() == [True, False, True]
        assert (a != Array('i8', [1, 0, 3])).tolist() == [False, True, False]
        assert (a == Array('f16', [1, 2, 0])).tolist() == [True, True, False]

    def test_equals_accepts_same_operands_as_ordering(self):
        a = Array('u8', [1, 2, 3])
        b = Array('i8', [1, 2, 3])
        for op in (operator.eq, operator.ne, operator.lt, operator.le,
                   operator.gt, operator.ge):
            assert op(a, b).dtype == Dtype('bool')

    def test_equals_with_unrelated_object_is_false(self):
        a = Array('u8', [1, 2, 3])
        assert (a == None) is False
        assert (a != None) is True
        assert (a == object()) is False
        assert (a == {'a': 1}) is False

    def test_equals_does_not_break_containment(self):
        # __eq__ must not raise, or `in`, dict lookups and assertEqual all break.
        a = Array('u8', [1, 2, 3])
        assert a not in [None, object()]
        assert a in [None, a]

    def test_equals_still_takes_sequences(self):
        a = Array('u8', [1, 2, 3])
        assert (a == [1, 0, 3]).tolist() == [True, False, True]
        assert (a == (1, 0, 3)).tolist() == [True, False, True]
        assert (a == array.array('B', [1, 0, 3])).tolist() == [True, False, True]

    @pytest.mark.parametrize('sequence', [list, tuple, lambda values: array.array('d', values)])
    @pytest.mark.parametrize('op', [operator.eq, operator.ne])
    @pytest.mark.parametrize('reverse', [False, True])
    @pytest.mark.parametrize('dtype, values, other', [
        ('f16', [1.0, 2.0], [1.0001, 2.0]),
        ('u8', [1, 2], [1.5, 2.0]),
        ('u8', [1, 2], [257, 2]),
        ('i8', [-1, 2], [-129, 2]),
    ])
    def test_sequence_comparisons_use_original_values(self, sequence, op, reverse, dtype, values, other):
        a = Array(dtype, values, trailing_bits='0b1')
        operand = sequence(other)
        original_data = a.data.copy()
        expected = [op(x, y) for x, y in zip(a, operand)]
        result = op(operand, a) if reverse else op(a, operand)
        assert isinstance(result, Array)
        assert result.dtype == Dtype('bool')
        assert result.to_list() == expected
        assert a.data == original_data
        assert list(operand) == other

    @pytest.mark.parametrize('op', [operator.eq, operator.ne])
    def test_sequence_comparison_with_empty_or_different_length(self, op):
        assert op(Array('u8'), []).to_list() == []
        with pytest.raises(ValueError, match='different lengths'):
            op(Array('u8', [1]), [257, 2])

    @pytest.mark.parametrize('op', [operator.eq, operator.ne])
    def test_sequence_comparison_does_not_coerce_strings(self, op):
        a = Array('hex8', ['ab', 'cd'])
        assert op(a, ['AB', 'cd']).to_list() == [op('ab', 'AB'), op('cd', 'cd')]

    def test_equals_with_bytes_is_elementwise(self):
        a = Array('bytes2', [b'ab', b'cd'])
        assert (a == b'ab').tolist() == [True, False]
        assert (a != b'ab').tolist() == [False, True]
        assert (a == bytearray(b'ab')).tolist() == [True, False]


class TestTruthValue:

    def test_empty_array_is_false(self):
        # Agrees with bool(Bits()), and lets `if not a:` test for emptiness.
        assert bool(Array('u8')) is False
        assert bool(Array('u8', [])) is False
        assert not Array('bool', [])

    def test_non_empty_array_is_ambiguous(self):
        for a in (Array('u8', [0]), Array('u8', [5]), Array('u8', [1, 2, 3]),
                  Array('bool', [False]), Array('bool', [True, True])):
            with pytest.raises(ValueError):
                bool(a)

    def test_comparison_result_cannot_be_used_as_a_boolean(self):
        # The reason for the guard: this used to be True whatever the values were.
        a = Array('i12', [1, 2, -3])
        b = Array('i12', [3, 2, -1])
        with pytest.raises(ValueError):
            if a == b:
                pass
        with pytest.raises(ValueError):
            assert a != b

    def test_ambiguity_message_offers_the_alternatives(self):
        with pytest.raises(ValueError) as e:
            bool(Array('u8', [1, 2]))
        msg = str(e.value)
        for hint in ('len()', 'equals()', 'all()', 'any()'):
            assert hint in msg

    def test_the_alternatives_all_work(self):
        a = Array('u8', [1, 2, 3])
        assert len(a) == 3
        assert a.equals(Array('u8', [1, 2, 3]))
        assert all(a == Array('u8', [1, 2, 3]))
        assert not any(a == Array('u8', [9, 9, 9]))


class TestAsType:

    def test_switching_int_types(self):
        a = Array('u8', [15, 42, 1])
        b = a.astype('i8')
        assert a.tolist() == b.tolist()
        assert b.dtype == Dtype('i8')

    def test_switching_float_types(self):
        a = Array('float64', [-990, 34, 1, 0.25])
        b = a.astype('float16')
        assert a.tolist() == b.tolist()
        assert b.dtype == Dtype('float16')


class TestReverseMethods:

    def test_radd(self):
        a = Array('u6', [1,2,3])
        b = 5 + a
        assert b.equals(Array('uint:6', [6, 7, 8]))

    def test_rmul(self):
        a = Array('bfloat', [4, 2, 8])
        b = 0.5 * a
        assert b.equals(Array('bfloat16', [2.0, 1.0, 4.0]))

    def test_rsub(self):
        a = Array('i90', [-1, -10, -100])
        b = 100 - a
        assert b.equals(Array('int90', [101, 110, 200]))

    def test_rsub_unsigned(self):
        # Every result fits in the dtype, so the intermediate negation must not be
        # what decides whether this works.
        a = Array('u8', [1, 2, 3])
        b = 5 - a
        assert b.equals(Array('u8', [4, 3, 2]))

    def test_rsub_signed_extreme(self):
        # -128 - -128 == 0, even though -(-128) doesn't fit in an i8.
        a = Array('i8', [-128, -1])
        b = -128 - a
        assert b.equals(Array('i8', [0, -127]))

    def test_rsub_out_of_range_reports_sub(self):
        a = Array('u8', [1, 2])
        with pytest.raises(ValueError) as e:
            _ = 0 - a
        assert 'sub' in str(e.value)

    def test_rmod(self):
        a = Array('i8', [1, 2, 4, 8, 10])
        with pytest.raises(TypeError):
            _ = 15 % a

    def test_rfloordiv(self):
        a = Array('>H', [1, 2, 3, 4, 5])
        with pytest.raises(TypeError):
            _ = 100 // a

    def test_rtruediv(self):
        a = Array('>H', [1, 2, 3, 4, 5])
        with pytest.raises(TypeError):
            _ = 100 / a

    def test_rand(self):
        a = Array('u8', [255, 8, 4, 2, 1, 0])
        b = '0x0f' & a
        assert b.tolist() == [15, 8, 4, 2, 1, 0]

    def test_ror(self):
        a = Array('u8', [255, 8, 4, 2, 1, 0])
        b = '0x0f' | a
        assert b.tolist() == [255, 15, 15, 15, 15, 15]

    def test_rxor(self):
        a = Array('u8', [255, 8, 4, 2, 1, 0])
        b = '0x01' ^ a
        assert b.tolist() == [254, 9, 5, 3, 0, 1]


class TestMisc:

    def test_invalid_type_assignment(self):
        a = Array('u8', [1,2,3])
        with pytest.raises(ValueError):
            a.dtype = 'penguin'

    def test_set_extended_slice(self):
        a = Array('bool', [0,1,1,1,0])
        with pytest.raises(ValueError):
            a[0:5:2] = [1, 0]

    def test_set_out_of_range_element(self):
        a = Array(Dtype('float', 16), [1, 2, 3, 4.5])
        a[3] = 100.0
        a[-4] = 100.0
        with pytest.raises(IndexError):
            a[4] = 100.0
        with pytest.raises(IndexError):
            a[-5] = 100.0

    def test_bytes(self):
        a = Array.from_zeros('bytes8', 5)
        assert a.data == b'\x00'*40
        assert len(a) == 5
        assert a.itemsize == 64

        b = Array.from_zeros('bytes1', 5)
        assert b.data == b'\x00'*5
        assert len(b) == 5
        assert b.itemsize == 8

    def test_bytes_elements_from_iterable(self):
        a = Array('bytes3', [b'ABC', b'DEF', b'ZZZ'])
        assert len(a) == 3
        assert a.itemsize == 24
        assert a.to_list() == [b'ABC', b'DEF', b'ZZZ']
        assert a[1] == b'DEF'

    def test_bytes_trailing_bits(self):
        b = Bits('0x000000, 0b111')
        a = Array('bytes1')
        a.data += b
        assert a.trailing_bits == '0b111'

    def test_operation_with_bool(self):
        x = Array('int4', [1, 2, 3, 4])
        y = Array('float16', [100, 2.0, 0.0, 4])
        x = x + (y == 0.0)
        assert x.tolist() == [1, 2, 4, 4]


@pytest.mark.parametrize("value", [[9, 300], [9, 'x']])
def test_failed_extended_slice_assignment_leaves_array_unchanged(value):
    # As for step-1 slices, a bad value shouldn't leave earlier elements written.
    a = Array('u8', [1, 2, 3, 4])
    with pytest.raises((ValueError, TypeError)):
        a[::2] = value
    assert a.to_list() == [1, 2, 3, 4]


def test_delete_out_of_range_index_has_message():
    a = Array('u8', [1])
    with pytest.raises(IndexError, match="out of range"):
        del a[5]
