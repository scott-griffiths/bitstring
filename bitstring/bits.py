from __future__ import annotations

import numbers
import os
import pathlib
import sys
import mmap
import array
import io
import functools
from contextlib import contextmanager
from typing import Union, Any, BinaryIO, TextIO, overload, Self
from collections.abc import Iterable, Iterator
from tibs import Mutibs, Tibs
import bitstring
from bitstring import utils
from bitstring.dtypes import Dtype, dtype_register
from bitstring.colour import Colour, should_use_color
from bitstring.helpers import validated_count

import bitstring.bitstore_helpers as helpers
import bitstring.bitstore as bitstore

ConstBitStore = bitstring.bitstore.ConstBitStore
MutableBitStore = bitstring.bitstore.MutableBitStore



# The tibs dtypes behind the float interpretations, resolved once at import from the
# equivalence table so there's a single source of truth for the mapping.
_TIBS_FLOATBE = {length: bitstore.tibs_dtype_for('f', length) for length in (16, 32, 64)}
_TIBS_FLOATLE = {length: bitstore.tibs_dtype_for('fle', length) for length in (16, 32, 64)}
_TIBS_BFLOATBE = bitstore.tibs_dtype_for('bfloat', 16)
_TIBS_BFLOATLE = bitstore.tibs_dtype_for('bfloatle', 16)
_TIBS_E8M0MXFP = bitstore.tibs_dtype_for('e8m0mxfp', 8)
_TIBS_MXINT = bitstore.tibs_dtype_for('mxint', 8)
_TIBS_P4BINARY = bitstore.tibs_dtype_for('p4binary', 8)
_TIBS_P3BINARY = bitstore.tibs_dtype_for('p3binary', 8)
_TIBS_E4M3MXFP = bitstore.tibs_dtype_for('e4m3mxfp_saturate', 8)
_TIBS_E5M2MXFP = bitstore.tibs_dtype_for('e5m2mxfp_saturate', 8)
_TIBS_E3M2MXFP = bitstore.tibs_dtype_for('e3m2mxfp', 6)
_TIBS_E2M3MXFP = bitstore.tibs_dtype_for('e2m3mxfp', 6)
_TIBS_E2M1MXFP = bitstore.tibs_dtype_for('e2m1mxfp', 4)

# The single 1 bit that ends the leading zeros of an exponential-Golomb code.
_ONE_BIT = ConstBitStore.from_bin('1')

# Lists and tuples are auto-promoted only when every item is one of these bit values.
_BitPattern = list[bool | int] | tuple[bool | int, ...]

# Things that can be converted to Bits when a Bits type is needed.
BitsType = Union['Bits', str, Tibs, Mutibs, _BitPattern, bytearray, bytes, memoryview]

# str -> immutable Bits, shared by _create_from_bitstype. Bounded like the dtype
# token cache: filled once with the strings a program actually uses, never evicted.
_promoted_str_cache: dict[str, 'Bits'] = {}
_PROMOTED_STR_CACHE_SIZE = 256

# Maximum number of digits to use in __str__ and __repr__.
MAX_CHARS: int = 250


def _is_bit_pattern(value: Any) -> bool:
    if not isinstance(value, (list, tuple)):
        return False
    return all(isinstance(x, bool) or (isinstance(x, numbers.Integral) and int(x) in (0, 1)) for x in value)


@contextmanager
def _open_file_source(source: str | pathlib.Path | BinaryIO) -> Iterator[tuple[mmap.mmap | bytes, int, str | None]]:
    """Map a file path or binary file object for reading, closing the mmap on exit.

    Yields the mmap (or empty bytes for an empty file), the bit offset of the file
    object's current position (zero for paths), and the filename if constructed from
    a path. Restores a file object's position if creating the mapping moved it.
    """
    if isinstance(source, (str, pathlib.Path)):
        with open(pathlib.Path(source), 'rb') as f:
            m = _mmap_or_empty(f.fileno())
            filename = f.name
        try:
            yield m, 0, filename
        finally:
            if not isinstance(m, bytes):
                m.close()
        return
    try:
        fileno = source.fileno()
        base_pos = source.tell()
    except (AttributeError, OSError, ValueError):
        raise TypeError(
            f"from_file() needs a file path or a file object that is open on a real file, "
            f"but received a {type(source).__name__}. For in-memory streams use from_bytes() "
            f"instead, e.g. 'from_bytes(stream.getvalue())'.")
    m = _mmap_or_empty(fileno)
    try:
        yield m, base_pos * 8, None
    finally:
        if not isinstance(m, bytes):
            m.close()
        if source.tell() != base_pos:
            source.seek(base_pos)


def _read_file_to_bitstore(
    store_cls: type[ConstBitStore] | type[MutableBitStore],
    source: str | pathlib.Path | BinaryIO,
    length: int | None,
    offset: int,
) -> tuple[Any, str | None]:
    """Validate offset/length and read bits from a file source into store_cls."""
    if type(offset) is not int:
        offset = validated_count(offset, "offset")
    if offset < 0:
        raise ValueError("Can't create bitstring with a negative offset.")
    if length is not None:
        if type(length) is not int:
            length = validated_count(length, "length")
        if length < 0:
            raise ValueError("Can't create bitstring with a negative length.")
    with _open_file_source(source) as (m, base_bits, filename):
        total_offset = offset + base_bits
        file_bits = len(m) * 8
        if total_offset > file_bits:
            raise ValueError(
                f"The offset of {total_offset} bits is greater than the file length ({file_bits} bits)."
            )
        if length is not None and total_offset + length > file_bits:
            raise ValueError(
                f"Can't use a length of {length} bits and an offset of {total_offset} bits as file length is only {file_bits} bits."
            )
        return store_cls.from_buffer(m, total_offset, length), (filename if total_offset == 0 else None)


def _mmap_or_empty(fileno: int) -> mmap.mmap | bytes:
    # mmap refuses an empty file, but there's nothing to map anyway.
    if os.fstat(fileno).st_size == 0:
        return b''
    return mmap.mmap(fileno, 0, access=mmap.ACCESS_READ)


class Bits:
    """A container holding an immutable sequence of bits.

    For a mutable container use the BitArray class instead.

    Methods:

    all() -- Check if all specified bits are set to 1 or 0.
    any() -- Check if any of specified bits are set to 1 or 0.
    copy() -- Return a copy of the bitstring.
    count() -- Count the number of bits set to 1 or 0.
    cut() -- Create generator of constant sized chunks.
    endswith() -- Return whether the bitstring ends with a sub-string.
    find() -- Find a sub-bitstring in the current bitstring.
    findall() -- Find all occurrences of a sub-bitstring in the current bitstring.
    from_bools() -- Create a bitstring from an iterable of bool-like values.
    from_bytes() -- Create a bitstring from a bytes-like object.
    from_dtype() -- Create a bitstring by packing a value according to a data type.
    from_file() -- Create a bitstring from a file path or binary file object.
    from_joined() -- Create a bitstring by concatenating a sequence of bitstrings.
    from_ones() -- Create a bitstring containing one bits.
    from_string() -- Create a bitstring from a formatted string.
    from_tibs() -- Create a bitstring from a tibs.Tibs or tibs.Mutibs instance.
    from_zeros() -- Create a bitstring containing zero bits.
    join() -- Join bitstrings together using current bitstring.
    pp() -- Pretty print the bitstring.
    rfind() -- Seek backwards to find a sub-bitstring.
    split() -- Create generator of chunks split by a delimiter.
    startswith() -- Return whether the bitstring starts with a sub-bitstring.
    to_immutable() -- Return the bitstring as an immutable Bits.
    to_mutable() -- Return the bitstring as a mutable BitArray.
    to_bools() -- Return the bitstring as a list of bools.
    to_bytes() -- Return bitstring as bytes, padding if needed.
    to_file() -- Write bitstring to file, padding if needed.
    to_tibs() -- Return the data as a tibs.Tibs instance.
    unpack() -- Interpret bits using format string.

    Special methods:

    Also available are the operators [], ==, !=, +, *, ~, <<, >>, &, |, ^.

    Properties:

    [GENERATED_PROPERTY_DESCRIPTIONS]

    """
    __slots__ = ('_bitstore', '_filename')

    def __init__(self, auto: BitsType | None = None, /, *, length: int | None = None,
                 **kwargs) -> None:
        """Either specify an 'auto' initialiser:
        A string of comma separated tokens, a bytes-like object, another bitstring or a list/tuple bit pattern.

        Or initialise via **kwargs with one (and only one) of:
        bin -- binary string representation, e.g. '0b001010'.
        hex -- hexadecimal string representation, e.g. '0x2ef'
        oct -- octal string representation, e.g. '0o777'.
        i -- a signed integer. int is a compatibility alias.
        u -- an unsigned integer. uint is a compatibility alias.
        f / float / fbe -- a big-endian floating point number.
        bool -- a boolean (True or False).
        se -- a signed exponential-Golomb code.
        ue -- an unsigned exponential-Golomb code.
        sie -- a signed interleaved exponential-Golomb code.
        uie -- an unsigned interleaved exponential-Golomb code.
        fle -- a little-endian floating point number.
        bfloat / bfloatbe - a big-endian bfloat format 16-bit floating point number.
        bfloatle -- a little-endian bfloat format 16-bit floating point number.
        ibe -- a signed big-endian whole byte integer.
        ile -- a signed little-endian whole byte integer.
        ube -- an unsigned big-endian whole byte integer.
        ule -- an unsigned little-endian whole byte integer.

        Other keyword arguments:
        length -- length of the bitstring in bits, if needed and appropriate.
                  It must be supplied for all integer and float initialisers.

        """
        pass

    def __new__(cls, auto: BitsType | None = None, /, *, length: int | None = None,
                **kwargs) -> Self:
        x = super().__new__(cls)
        if auto is None and not kwargs:
            if length is not None:
                raise ValueError(
                    f"A length can't be given without an initialiser. "
                    f"Use '{cls.__name__}.from_zeros({length})' to create a zero-filled bitstring."
                )
            x._bitstore = ConstBitStore.from_zeros(0)
            return x
        if type(auto) is str and length is None and not kwargs:
            # Fast path for the most common initialiser. str_to_bitstore is cached and
            # returns an immutable store, so there's no more work for _initialise to do.
            x._bitstore = helpers.str_to_bitstore(auto)
            return x
        x._initialise(auto, length, immutable=True, **kwargs)
        return x

    @classmethod
    def _create_from_bitstype(cls, auto: BitsType, /) -> Self:
        """Promote an internal BitsType method argument to a bitstring.

        List and tuple values are promoted only when they contain 0, 1, True
        or False values. Other iterables require explicit factories.
        """
        if isinstance(auto, cls):
            return auto
        if type(auto) is str and cls is Bits:
            # Sharing one immutable Bits per string skips an allocation on a very
            # common pattern - comparing or searching against a string literal in
            # a loop. Only for exactly Bits: a subclass may be mutable.
            b = _promoted_str_cache.get(auto)
            if b is None:
                b = super().__new__(cls)
                b._set_from_bitstype(auto)
                if len(_promoted_str_cache) < _PROMOTED_STR_CACHE_SIZE:
                    _promoted_str_cache[auto] = b
            return b
        b = super().__new__(cls)
        b._set_from_bitstype(auto)
        return b

    def _initialise(self, auto: Any, /, length: int | None, immutable: bool, **kwargs) -> None:
        if auto is not None:
            if kwargs:
                # These used to be silently ignored, which hid a misspelt 'length' too.
                names = ', '.join(f"'{k}'" for k in kwargs)
                raise ValueError(
                    f"Exactly one initialiser is needed, but received a positional initialiser "
                    f"as well as the keyword{'s' if len(kwargs) > 1 else ''} {names}.")
            # The checks below reject initialiser forms that were removed in 5.0. None of
            # them can apply to an accepted type, and several are abc instance checks,
            # which are far from free on this path - so skip them for the common cases.
            if not isinstance(auto, _ACCEPTED_AUTO_TYPES):
                self._reject_removed_auto(auto)
            self._setauto(auto, length)
        else:
            if len(kwargs) != 1:
                raise ValueError("Exactly one initialiser keyword is required.")
            k, v = kwargs.popitem()
            if k == 'bytes':
                raise ValueError(
                    f"The 'bytes' keyword has been removed. "
                    f"Use '{self.__class__.__name__}.from_bytes(...)' instead."
                )
            if k == 'filename':
                raise ValueError(
                    f"The 'filename' keyword has been removed. "
                    f"Use '{self.__class__.__name__}.from_file(...)' instead."
                )
            if k == 'auto':
                raise ValueError(
                    f"The 'auto' parameter should not be given explicitly - just use the first positional argument. "
                    f"Instead of '{self.__class__.__name__}(auto=x)' use '{self.__class__.__name__}(x)'.")
            dtype = Dtype(k, length)
            if not dtype._is_property:
                raise ValueError(
                    f"The '{dtype.name}' dtype can only be used in a format string, not as an "
                    f"initialiser keyword. Use '{self.__class__.__name__}(...)' with a format "
                    f"string instead.")
            dtype._set_fn(self, v)
            if dtype.bitlength is not None and len(self) != dtype.bitlength:
                # Some setters take a length and use it, and some take one and ignore
                # it, which their signatures don't distinguish. Checking the result
                # catches the second kind rather than dropping the length silently.
                # The length can come from the keyword itself too, as in hex8='ff'.
                if length is None:
                    raise ValueError(
                        f"The '{k}' initialiser needs a value that is {dtype.bitlength} bits long, "
                        f"but the value given is {len(self)} bits long.")
                raise ValueError(
                    f"A length of {length} was supplied for the '{dtype.name}' initialiser, "
                    f"but the value given is {len(self)} bits long.")
        if immutable:
            self._bitstore = self._bitstore.to_const()
        else:
            # Nearly every setter leaves a ConstBitStore, so this is the conversion.
            self._bitstore = self._bitstore._mutable_copy()

    def _reject_removed_auto(self, auto: Any, /) -> None:
        """Raise TypeError for initialiser forms that were removed in 5.0.

        Only called for types outside _ACCEPTED_AUTO_TYPES, which the checks here assume.
        """
        if isinstance(auto, numbers.Integral):
            raise TypeError(
                f"It's no longer possible to initialise a bitstring from an integer. "
                f"Use '{self.__class__.__name__}.from_zeros({int(auto)})' instead of "
                f"'{self.__class__.__name__}({int(auto)})'."
            )
        if isinstance(auto, io.BytesIO):
            raise TypeError(
                f"It's no longer possible to initialise a bitstring directly from a BytesIO object. "
                f"Use '{self.__class__.__name__}.from_bytes(bytes_io.getvalue())' instead."
            )
        if isinstance(auto, io.BufferedReader):
            raise TypeError(
                f"It's no longer possible to initialise a bitstring directly from a file object. "
                f"Use '{self.__class__.__name__}.from_file(file)' instead."
            )
        if isinstance(auto, array.array):
            raise TypeError(
                f"It's no longer possible to initialise a bitstring directly from an array object. "
                f"Use '{self.__class__.__name__}.from_bytes(array_obj.tobytes())' instead."
            )
        if isinstance(auto, (list, tuple)) and not _is_bit_pattern(auto):
            raise TypeError(
                f"Only lists and tuples containing 0, 1, True or False can be used for automatic bit pattern "
                f"promotion. Use '{self.__class__.__name__}.from_bools(iterable)' for other iterables."
            )
        if isinstance(auto, Iterable) and not isinstance(auto, (list, tuple)):
            raise TypeError(
                f"It's no longer possible to initialise a bitstring directly from an arbitrary iterable. "
                f"Use '{self.__class__.__name__}.from_bools(iterable)' instead."
            )

    def __getattr__(self, attribute: str) -> Any:
        # Support for arbitrary attributes like u16 or f64.
        try:
            d = Dtype(attribute)
        except ValueError:
            raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{attribute}'.")
        if not d._is_property:
            # 'pad' and 'bits' are usable in format strings but aren't interpretations,
            # so they don't appear in the attribute namespace.
            raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{attribute}'. "
                                 f"The '{d.name}' dtype can only be used in a format string.")
        if d.bitlength is not None and len(self) != d.bitlength:
            # The attribute exists; this bitstring's length just can't be read as it.
            raise ValueError(
                f"bitstring length {len(self)} doesn't match length {d.bitlength} of property '{attribute}'.")
        return d._get_fn(self)

    def __iter__(self) -> Iterable[bool]:
        return iter(self._bitstore)

    def __copy__(self) -> Self:
        """Return a new copy of the Bits for the copy module."""
        # Note that if you want a new copy (different ID), use _copy instead.
        # The copy can return self as it's immutable.
        return self

    def __lt__(self, other: Any) -> bool:
        # bitstrings can't really be ordered.
        return NotImplemented

    def __gt__(self, other: Any) -> bool:
        return NotImplemented

    def __le__(self, other: Any) -> bool:
        return NotImplemented

    def __ge__(self, other: Any) -> bool:
        return NotImplemented

    def __add__(self, bs: BitsType) -> Self:
        """Concatenate bitstrings and return new bitstring.

        bs -- the bitstring to append.

        """
        bs = self.__class__._create_from_bitstype(bs)
        s = super().__new__(self.__class__)
        s._bitstore = self._bitstore + bs._bitstore
        return s

    def __radd__(self, bs: BitsType) -> Self:
        """Append current bitstring to bs and return new bitstring.

        bs -- An object that can be 'auto' initialised as a bitstring that will be appended to.

        """
        bs = Bits._create_from_bitstype(bs)
        s = object.__new__(self.__class__)
        # The store type follows self, as bs may be immutable even when self isn't.
        s._bitstore = type(self._bitstore).join((bs._bitstore, self._bitstore))
        return s

    @overload
    def __getitem__(self, key: slice, /) -> Self:
        ...

    @overload
    def __getitem__(self, key: int, /) -> bool:
        ...

    def __getitem__(self, key: slice | int, /) -> Self | bool:
        """Return a new bitstring representing a slice of the current bitstring.

        >>> print(Bits('0b00110')[1:4])
        '0b011'

        """
        # Special cases for int and slice for performance reasons.
        if type(key) is int:
            return bool(self._bitstore.getindex(key))
        if type(key) is slice:
            bs = super().__new__(self.__class__)
            bs._bitstore = self._bitstore.getslice_withstep(key)
            return bs
        if isinstance(key, numbers.Integral):
            return bool(self._bitstore.getindex(key))
        bs = super().__new__(self.__class__)
        bs._bitstore = self._bitstore.getslice_withstep(key)
        return bs

    def __len__(self) -> int:
        """Return the length of the bitstring in bits."""
        return len(self._bitstore)

    def __bytes__(self) -> bytes:
        return self.to_bytes()

    def __str__(self) -> str:
        """Return approximate string representation of bitstring for printing.

        Short strings will be given wholly in hexadecimal or binary. Longer
        strings may be part hexadecimal and part binary. Very long strings will
        be truncated with '...'.

        """
        length = len(self)
        if not length:
            return ''
        if length > MAX_CHARS * 4:
            # Too long for hex. Truncate...
            return ''.join(('0x', self[0:MAX_CHARS*4]._gethex(), '...'))
        # If it's quite short and we can't do hex then use bin
        if length < 32 and length % 4 != 0:
            return '0b' + self.bin
        # If we can use hex then do so
        if not length % 4:
            return '0x' + self.hex
        # Otherwise first we do as much as we can in hex
        # then add on 1, 2 or 3 bits on at the end
        bits_at_end = length % 4
        return ''.join(('0x', self[0:length - bits_at_end]._gethex(),
                        ', ', '0b', self[length - bits_at_end:]._getbin()))

    def _repr(self, classname: str, length: int, pos: int):
        pos_string = f', pos={pos}' if pos else ''
        if hasattr(self, '_filename') and self._filename:
            return f"{classname}.from_file({self._filename!r}, length={length})"
        else:
            s = self.__str__()
            lengthstring = ''
            if s.endswith('...'):
                lengthstring = f'  # length={length}'
            return f"{classname}('{s}'{pos_string}){lengthstring}"

    def __repr__(self) -> str:
        """Return representation that could be used to recreate the bitstring.

        If the returned string is too long it will be truncated. See __str__().

        """
        return self._repr(self.__class__.__name__, len(self), 0)

    def __eq__(self, bs: Any, /) -> bool:
        """Return True if two bitstrings have the same binary representation.

        The other value is promoted, so strings, bytes-like objects and bit-pattern lists
        compare equal to a bitstring with the same bits. Anything that can't be promoted
        is unequal rather than an error, including a string that isn't a valid format.
        __hash__ deliberately doesn't promote, so a bitstring in a set or dict matches
        only other bitstrings - many strings describe the same bits and they don't share
        a hash.

        >>> BitArray('0b1110') == '0xe'
        True

        """
        try:
            return self._bitstore == Bits._create_from_bitstype(bs)._bitstore
        except (TypeError, ValueError):
            # A ValueError means the value doesn't describe any bits at all, which makes
            # it unequal to every bitstring - the same answer as a wrong type gets.
            return False

    def __ne__(self, bs: Any, /) -> bool:
        """Return False if two bitstrings have the same binary representation.

        >>> BitArray('0b111') == '0x7'
        False

        """
        return not self.__eq__(bs)

    def __invert__(self) -> Self:
        """Return bitstring with every bit inverted.

        """
        s = self.__class__.__new__(self.__class__)
        s._bitstore = ~self._bitstore
        return s

    def __lshift__(self, n: int, /) -> Self:
        """Return bitstring with bits shifted by n to the left.

        n -- the number of bits to shift. Must be >= 0.

        """
        if n < 0:
            raise ValueError("Cannot shift by a negative amount.")
        if not len(self):
            return self._copy()
        s = object.__new__(self.__class__)
        s._bitstore = self._bitstore << n
        return s

    def __rshift__(self, n: int, /) -> Self:
        """Return bitstring with bits shifted by n to the right.

        n -- the number of bits to shift. Must be >= 0.

        """
        if n < 0:
            raise ValueError("Cannot shift by a negative amount.")
        if not len(self):
            return self._copy()
        s = object.__new__(self.__class__)
        s._bitstore = self._bitstore >> n
        return s

    def __mul__(self, n: int, /) -> Self:
        """Return bitstring consisting of n concatenations of self.

        Called for expression of the form 'a = b*3'.
        n -- The number of concatenations. Must be >= 0.

        """
        if n < 0:
            raise ValueError("Cannot multiply by a negative integer.")
        if n == 0:
            return self.__class__()
        s = self._copy()
        s._imul(n)
        return s

    def _imul(self, n: int, /) -> Self:
        """Concatenate n copies of self in place. Return self."""
        self._bitstore *= n
        return self

    def __rmul__(self, n: int, /) -> Self:
        """Return bitstring consisting of n concatenations of self.

        Called for expressions of the form 'a = 3*b'.
        n -- The number of concatenations. Must be >= 0.

        """
        return self.__mul__(n)

    def __and__(self, bs: BitsType, /) -> Self:
        """Bit-wise 'and' between two bitstrings. Returns new bitstring.

        bs -- The bitstring to '&' with.

        Raises ValueError if the two bitstrings have differing lengths.

        """
        if bs is self:
            return self.copy()
        bs = Bits._create_from_bitstype(bs)
        s = object.__new__(self.__class__)
        s._bitstore = self._bitstore & bs._bitstore
        return s

    def __rand__(self, bs: BitsType, /) -> Self:
        """Bit-wise 'and' between two bitstrings. Returns new bitstring.

        bs -- the bitstring to '&' with.

        Raises ValueError if the two bitstrings have differing lengths.

        """
        return self.__and__(bs)

    def __or__(self, bs: BitsType, /) -> Self:
        """Bit-wise 'or' between two bitstrings. Returns new bitstring.

        bs -- The bitstring to '|' with.

        Raises ValueError if the two bitstrings have differing lengths.

        """
        if bs is self:
            return self.copy()
        bs = Bits._create_from_bitstype(bs)
        s = object.__new__(self.__class__)
        s._bitstore = self._bitstore | bs._bitstore
        return s

    def __ror__(self, bs: BitsType, /) -> Self:
        """Bit-wise 'or' between two bitstrings. Returns new bitstring.

        bs -- The bitstring to '|' with.

        Raises ValueError if the two bitstrings have differing lengths.

        """
        return self.__or__(bs)

    def __xor__(self, bs: BitsType, /) -> Self:
        """Bit-wise 'xor' between two bitstrings. Returns new bitstring.

        bs -- The bitstring to '^' with.

        Raises ValueError if the two bitstrings have differing lengths.

        """
        bs = Bits._create_from_bitstype(bs)
        s = object.__new__(self.__class__)
        s._bitstore = self._bitstore ^ bs._bitstore
        return s

    def __rxor__(self, bs: BitsType, /) -> Self:
        """Bit-wise 'xor' between two bitstrings. Returns new bitstring.

        bs -- The bitstring to '^' with.

        Raises ValueError if the two bitstrings have differing lengths.

        """
        return self.__xor__(bs)

    def __contains__(self, bs: BitsType, /) -> bool:
        """Return whether bs is contained in the current bitstring.

        bs -- The bitstring to search for.

        """
        found = Bits.find(self, bs, bytealigned=False)
        return found is not None

    def __hash__(self) -> int:
        """Return an integer hash of the object.

        Only bitstrings hash equal to bitstrings. Unlike __eq__ this doesn't promote, so
        Bits('0xff') in {'0xff'} is False. See __eq__.
        """
        # The core hashes consistently with its own equality, which is what __eq__ uses.
        return hash(self._bitstore.to_tibs())

    def __bool__(self) -> bool:
        """Return False if bitstring is empty, otherwise return True."""
        return len(self) != 0

    def _clear(self) -> None:
        """Reset the bitstring to an empty state."""
        self._bitstore.clear()

    def _set_from_bitstype(self, s: BitsType, /) -> None:
        """Set bitstring from an internal BitsType promotion source."""
        if isinstance(s, str):
            self._bitstore = helpers.str_to_bitstore(s)
        elif isinstance(s, Bits):
            self._bitstore = s._bitstore.copy()
        elif isinstance(s, (Tibs, Mutibs)):
            self._bitstore = ConstBitStore.from_tibs(s)
        elif isinstance(s, (bytes, bytearray, memoryview)):
            self._bitstore = ConstBitStore.from_bytes(s)
        elif isinstance(s, io.BytesIO):
            raise TypeError(
                f"Cannot promote a BytesIO object to a bitstring. "
                f"Use '{self.__class__.__name__}.from_bytes(bytes_io.getvalue())' explicitly."
            )
        elif isinstance(s, io.BufferedReader):
            raise TypeError(
                f"Cannot promote a file object to a bitstring. "
                f"Use '{self.__class__.__name__}.from_file(file)' explicitly."
            )
        elif isinstance(s, array.array):
            raise TypeError(
                f"Cannot promote an array object to a bitstring. "
                f"Use '{self.__class__.__name__}.from_bytes(array_obj.tobytes())' explicitly."
            )
        elif _is_bit_pattern(s):
            self._bitstore = ConstBitStore.from_bools(s)
        elif isinstance(s, (list, tuple)):
            raise TypeError(
                f"Only lists and tuples containing 0, 1, True or False can be promoted to a bitstring. "
                f"Use '{self.__class__.__name__}.from_bools(iterable)' for other iterables."
            )
        elif isinstance(s, Iterable):
            raise TypeError(
                f"Only lists and tuples containing 0, 1, True or False can be promoted to a bitstring. "
                f"Use '{self.__class__.__name__}.from_bools(iterable)' explicitly for other iterables."
            )
        elif isinstance(s, numbers.Integral):
            raise TypeError(
                f"It's no longer possible to initialise a bitstring from an integer. "
                f"Use '{self.__class__.__name__}.from_zeros({int(s)})' instead of "
                f"'{self.__class__.__name__}({int(s)})'."
            )
        else:
            raise TypeError(f"Cannot initialise bitstring from type '{type(s)}'.")

    def _setauto(self, s: BitsType, length: int | None, /) -> None:
        """Set a public constructor auto value, after removed forms were rejected."""
        if length is None:
            if isinstance(s, Bits):
                # Shared rather than copied: _initialise always converts the store
                # afterwards, which makes the one copy needed (or none, Bits to Bits).
                self._bitstore = s._bitstore
                return
            self._set_from_bitstype(s)
            return

        if isinstance(s, (str, Bits, Tibs, Mutibs, bytes, bytearray, memoryview, list, tuple)):
            raise ValueError(f"Cannot initialise bitstring from type '{type(s)}' when using an explicit length.")
        raise TypeError(f"Cannot initialise bitstring from type '{type(s)}'.")

    def _setfile(self, source: str | pathlib.Path | BinaryIO, length: int | None = None, offset: int = 0) -> None:
        """Use a file path or binary file object as the source of bits.

        For file objects the bits are taken from the current file position onwards.
        """
        self._bitstore, filename = _read_file_to_bitstore(ConstBitStore, source, length, offset)
        if filename is not None:
            self._filename = filename

    def _setbits(self, bs: BitsType, length: None = None) -> None:
        bs = Bits._create_from_bitstype(bs)
        # A snapshot, as a BitArray comes back from the promotion as itself, and sharing
        # its store would let later changes to it show through the packed Bits.
        self._bitstore = bs._bitstore.to_const()

    def _setp3binary(self, f: float) -> None:
        self._bitstore = helpers.p3binary2bitstore(f)

    def _setp4binary(self, f: float) -> None:
        self._bitstore = helpers.p4binary2bitstore(f)

    def _sete4m3mxfp_saturate(self, f: float) -> None:
        self._bitstore = helpers.e4m3mxfp_saturate2bitstore(f)

    def _sete4m3mxfp_overflow(self, f: float) -> None:
        self._bitstore = helpers.e4m3mxfp_overflow2bitstore(f)

    def _sete5m2mxfp_saturate(self, f: float) -> None:
        self._bitstore = helpers.e5m2mxfp_saturate2bitstore(f)

    def _sete5m2mxfp_overflow(self, f: float) -> None:
        self._bitstore = helpers.e5m2mxfp_overflow2bitstore(f)

    def _sete3m2mxfp(self, f: float) -> None:
        self._bitstore = helpers.e3m2mxfp2bitstore(f)

    def _sete2m3mxfp(self, f: float) -> None:
        self._bitstore = helpers.e2m3mxfp2bitstore(f)

    def _sete2m1mxfp(self, f: float) -> None:
        self._bitstore = helpers.e2m1mxfp2bitstore(f)

    def _sete8m0mxfp(self, f: float) -> None:
        self._bitstore = helpers.e8m0mxfp2bitstore(f)

    def _setmxint(self, f: float) -> None:
        self._bitstore = helpers.mxint2bitstore(f)

    def _setbytes(self, data: bytearray | bytes | memoryview, length:None = None) -> None:
        """Set the data from a bytes or bytearray object."""
        self._bitstore = ConstBitStore.from_bytes(data)

    def _setbytes_with_truncation(self, data: bytearray | bytes | memoryview, length: int | None = None, offset: int | None = None) -> None:
        """Set the data from a bytes or bytearray object, with optional offset and length truncations."""
        # The store checks the offset and length against the number of bytes, which for a
        # memoryview isn't len(data) unless its format is 'B'.
        self._bitstore = ConstBitStore.from_bytes(data, offset=offset, length=length)

    def _getbytes(self) -> bytes:
        """Return the data as an ordinary bytes object."""
        if len(self) % 8:
            raise ValueError("Cannot interpret as bytes unambiguously - not multiple of 8 bits.")
        return self._bitstore.to_bytes()

    def _readbytes(self, pos: int, length: int) -> bytes:
        return self._bitstore.read_bytes(pos, length)

    # Maps each byte, decoded as latin-1, to itself if it's printable ASCII. Control
    # characters, DEL and non-ASCII use the value from the 'Latin Extended-A' unicode block.
    _printable_table = {x: 0x100 + x for x in range(0x100) if x < 0x20 or x >= 0x7f}

    def _getbytes_printable(self) -> str:
        """Return an approximation of the data as a string of printable characters."""
        return self._getbytes().decode('latin-1').translate(Bits._printable_table)

    def _maybe_use_existing_length(self, length: int | None) -> int | None:
        """Use the current bit length when resetting an already-initialised bitstring."""
        if length is not None:
            return length
        try:
            current_length = len(self._bitstore)
        except AttributeError:
            return None
        return current_length or None

    def _setuint(self, uint: int, length: int | None = None) -> None:
        """Reset the bitstring to have given unsigned int interpretation."""
        length = self._maybe_use_existing_length(length)
        if length is None or length == 0:
            raise ValueError("A non-zero length must be specified with a 'u' initialiser.")
        self._bitstore = helpers.int2bitstore(uint, length, False)

    def _getuint(self) -> int:
        """Return data as an unsigned int."""
        if len(self) == 0:
            raise ValueError("Cannot interpret a zero length bitstring as an integer.")
        return self._bitstore.to_u()

    def _readuint(self, pos: int, length: int) -> int:
        return self._bitstore.read_u(pos, length)

    def _setint(self, int_: int, length: int | None = None) -> None:
        """Reset the bitstring to have given signed int interpretation."""
        length = self._maybe_use_existing_length(length)
        if length is None or length == 0:
            raise ValueError("A non-zero length must be specified with an 'i' initialiser.")
        self._bitstore = helpers.int2bitstore(int_, length, True)

    def _getint(self) -> int:
        """Return data as a two's complement signed int."""
        if len(self) == 0:
            raise ValueError("Cannot interpret bitstring without a length as an integer.")
        return self._bitstore.to_i()

    def _readint(self, pos: int, length: int) -> int:
        return self._bitstore.read_i(pos, length)

    def _setuintbe(self, uintbe: int, length: int | None = None) -> None:
        """Set the bitstring to a big-endian unsigned int interpretation."""
        length = self._maybe_use_existing_length(length)
        if length is None or length == 0:
            raise ValueError("A non-zero length must be specified with a 'ube' initialiser.")
        if length % 8:
            # Only reachable when the length is the bitstring's own, as the dtype checks any other.
            raise ValueError(f"Big-endian integers must be whole-byte. Length = {length} bits.")
        self._bitstore = helpers.int2bitstore(uintbe, length, False)

    def _getuintbe(self) -> int:
        """Return data as a big-endian two's complement unsigned int."""
        if len(self) % 8:
            raise ValueError(f"Big-endian integers must be whole-byte. Length = {len(self)} bits.")
        return self._getuint()

    def _readuintbe(self, pos: int, length: int) -> int:
        return self._readuint(pos, length)

    def _setintbe(self, intbe: int, length: int | None = None) -> None:
        """Set bitstring to a big-endian signed int interpretation."""
        length = self._maybe_use_existing_length(length)
        if length is None or length == 0:
            raise ValueError("A non-zero length must be specified with an 'ibe' initialiser.")
        if length % 8:
            raise ValueError(f"Big-endian integers must be whole-byte. Length = {length} bits.")
        self._bitstore = helpers.int2bitstore(intbe, length, True)

    def _getintbe(self) -> int:
        """Return data as a big-endian two's complement signed int."""
        if len(self) % 8:
            raise ValueError(f"Big-endian integers must be whole-byte. Length = {len(self)} bits.")
        return self._getint()

    def _readintbe(self, pos: int, length: int) -> int:
        return self._readint(pos, length)

    def _setuintle(self, uintle: int, length: int | None = None) -> None:
        length = self._maybe_use_existing_length(length)
        if length is None or length == 0:
            raise ValueError("A non-zero length must be specified with a 'ule' initialiser.")
        self._bitstore = helpers.intle2bitstore(uintle, length, False)

    def _getuintle(self) -> int:
        """Interpret as a little-endian unsigned int."""
        if len(self) % 8:
            raise ValueError(f"Little-endian integers must be whole-byte. Length = {len(self)} bits.")
        return self._bitstore.to_value(bitstore.tibs_dtype_for('ule', len(self)), 0, len(self))

    def _readuintle(self, pos: int, length: int) -> int:
        return self._bitstore.to_value(bitstore.tibs_dtype_for('ule', length), pos, pos + length)

    def _setintle(self, intle: int, length: int | None = None) -> None:
        length = self._maybe_use_existing_length(length)
        if length is None or length == 0:
            raise ValueError("A non-zero length must be specified with an 'ile' initialiser.")
        self._bitstore = helpers.intle2bitstore(intle, length, True)

    def _getintle(self) -> int:
        """Interpret as a little-endian signed int."""
        if len(self) % 8:
            raise ValueError(f"Little-endian integers must be whole-byte. Length = {len(self)} bits.")
        return self._bitstore.to_value(bitstore.tibs_dtype_for('ile', len(self)), 0, len(self))

    def _readintle(self, pos: int, length: int) -> int:
        return self._bitstore.to_value(bitstore.tibs_dtype_for('ile', length), pos, pos + length)

    # The saturate and overflow variants of e4m3 and e5m2 share a getter: the two
    # differ only in how out-of-range values are packed, not in how bits decode.
    # Note that 'overflow' means something different for each format, as E4M3 has
    # no infinities: E5M2 overflows to ±inf, but E4M3 has nowhere to go but NaN.

    def _getp4binary(self) -> float:
        return self._bitstore.to_value(_TIBS_P4BINARY, 0, 8)

    def _readp4binary(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_P4BINARY, pos, pos + length)

    def _getp3binary(self) -> float:
        return self._bitstore.to_value(_TIBS_P3BINARY, 0, 8)

    def _readp3binary(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_P3BINARY, pos, pos + length)

    def _gete4m3mxfp(self) -> float:
        return self._bitstore.to_value(_TIBS_E4M3MXFP, 0, 8)

    def _reade4m3mxfp(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_E4M3MXFP, pos, pos + length)

    def _gete5m2mxfp(self) -> float:
        return self._bitstore.to_value(_TIBS_E5M2MXFP, 0, 8)

    def _reade5m2mxfp(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_E5M2MXFP, pos, pos + length)

    def _gete3m2mxfp(self) -> float:
        return self._bitstore.to_value(_TIBS_E3M2MXFP, 0, 6)

    def _reade3m2mxfp(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_E3M2MXFP, pos, pos + length)

    def _gete2m3mxfp(self) -> float:
        return self._bitstore.to_value(_TIBS_E2M3MXFP, 0, 6)

    def _reade2m3mxfp(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_E2M3MXFP, pos, pos + length)

    def _gete2m1mxfp(self) -> float:
        return self._bitstore.to_value(_TIBS_E2M1MXFP, 0, 4)

    def _reade2m1mxfp(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_E2M1MXFP, pos, pos + length)

    def _gete8m0mxfp(self) -> float:
        return self._bitstore.to_value(_TIBS_E8M0MXFP, 0, 8)

    def _reade8m0mxfp(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_E8M0MXFP, pos, pos + length)

    def _getmxint(self) -> float:
        return self._bitstore.to_value(_TIBS_MXINT, 0, 8)

    def _readmxint(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_MXINT, pos, pos + length)

    def _setfloat(self, f: float, length: int | None, big_endian: bool) -> None:
        length = self._maybe_use_existing_length(length)
        if length is None or length not in [16, 32, 64]:
            raise ValueError("A length of 16, 32, or 64 must be specified with a float initialiser.")
        self._bitstore = helpers.float2bitstore(f, length, big_endian)

    def _setfloatbe(self, f: float, length: int | None = None) -> None:
        self._setfloat(f, length, True)

    def _getfloatbe(self) -> float:
        """Interpret the whole bitstring as a big-endian float."""
        length = len(self)
        return self._bitstore.to_value(_TIBS_FLOATBE[length], 0, length)

    def _readfloatbe(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_FLOATBE[length], pos, pos + length)

    def _setfloatle(self, f: float, length: int | None = None) -> None:
        self._setfloat(f, length, False)

    def _getfloatle(self) -> float:
        """Interpret the whole bitstring as a little-endian float."""
        length = len(self)
        return self._bitstore.to_value(_TIBS_FLOATLE[length], 0, length)

    def _readfloatle(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_FLOATLE[length], pos, pos + length)

    def _getbfloatbe(self) -> float:
        return self._bitstore.to_value(_TIBS_BFLOATBE, 0, 16)

    def _readbfloatbe(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_BFLOATBE, pos, pos + length)

    def _setbfloatbe(self, f: float | str, length: int | None = None) -> None:
        if length is not None and length != 16:
            raise ValueError(f"bfloats must be length 16, received a length of {length} bits.")
        self._bitstore = helpers.bfloat2bitstore(f, True)

    def _getbfloatle(self) -> float:
        return self._bitstore.to_value(_TIBS_BFLOATLE, 0, 16)

    def _readbfloatle(self, pos: int, length: int) -> float:
        return self._bitstore.to_value(_TIBS_BFLOATLE, pos, pos + length)

    def _setbfloatle(self, f: float | str, length: int | None = None) -> None:
        if length is not None and length != 16:
            raise ValueError(f"bfloats must be length 16, received a length of {length} bits.")
        self._bitstore = helpers.bfloat2bitstore(f, False)

    def _setue(self, i: int) -> None:
        """Initialise bitstring with unsigned exponential-Golomb code for integer i.

        Raises ValueError if i < 0.

        """
        self._bitstore = helpers.ue2bitstore(i)

    def _readue(self, pos: int) -> tuple[int, int]:
        """Return interpretation of next bits as unsigned exponential-Golomb code.

        Raises ReadError if the end of the bitstring is encountered while
        reading the code.

        """
        length = len(self)
        first_one = self._bitstore.find(_ONE_BIT, pos, length) if pos < length else None
        if first_one is None:
            raise bitstring.ReadError("Read off end of bitstring trying to read code.")
        # The code is n zeros, then n + 1 bits giving the value plus one.
        bits = 2 * (first_one - pos) + 1
        if pos + bits > length:
            raise bitstring.ReadError("Read off end of bitstring trying to read code.")
        return self._bitstore.read_u(first_one, bits - (first_one - pos)) - 1, pos + bits

    @staticmethod
    def _incomplete_code_error(name: str, length: int) -> ValueError:
        return ValueError(f"Bitstring is not a single '{name}' code: its {length} bits end "
                          f"part way through one.")

    def _getue(self) -> tuple[int, int]:
        try:
            return self._readue(0)
        except bitstring.ReadError:
            raise Bits._incomplete_code_error('ue', len(self)) from None

    def _getse(self) -> tuple[int, int]:
        try:
            return self._readse(0)
        except bitstring.ReadError:
            raise Bits._incomplete_code_error('se', len(self)) from None

    def _getuie(self) -> tuple[int, int]:
        try:
            return self._readuie(0)
        except bitstring.ReadError:
            raise Bits._incomplete_code_error('uie', len(self)) from None

    def _getsie(self) -> tuple[int, int]:
        try:
            return self._readsie(0)
        except bitstring.ReadError:
            raise Bits._incomplete_code_error('sie', len(self)) from None

    def _setse(self, i: int) -> None:
        """Initialise bitstring with signed exponential-Golomb code for integer i."""
        self._bitstore = helpers.se2bitstore(i)

    def _readse(self, pos: int) -> tuple[int, int]:
        """Return interpretation of next bits as a signed exponential-Golomb code.

        Advances position to after the read code.

        Raises ReadError if the end of the bitstring is encountered while
        reading the code.

        """
        codenum, pos = self._readue(pos)
        m = (codenum + 1) // 2
        return (m, pos) if codenum % 2 else (-m, pos)

    def _setuie(self, i: int) -> None:
        """Initialise bitstring with unsigned interleaved exponential-Golomb code for integer i.

        Raises ValueError if i < 0.

        """
        self._bitstore = helpers.uie2bitstore(i)

    def _readuie(self, pos: int) -> tuple[int, int]:
        """Return interpretation of next bits as unsigned interleaved exponential-Golomb code.

        Raises ReadError if the end of the bitstring is encountered while
        reading the code.

        """
        getindex = self._bitstore.getindex
        try:
            codenum: int = 1
            while not getindex(pos):
                codenum = (codenum << 1) + getindex(pos + 1)
                pos += 2
            pos += 1
        except IndexError:
            raise bitstring.ReadError("Read off end of bitstring trying to read code.")
        return codenum - 1, pos

    def _setsie(self, i: int, ) -> None:
        """Initialise bitstring with signed interleaved exponential-Golomb code for integer i."""
        self._bitstore = helpers.sie2bitstore(i)

    def _readsie(self, pos: int) -> tuple[int, int]:
        """Return interpretation of next bits as a signed interleaved exponential-Golomb code.

        Advances position to after the read code.

        Raises ReadError if the end of the bitstring is encountered while
        reading the code.

        """
        codenum, pos = self._readuie(pos)
        if not codenum:
            return 0, pos
        try:
            return (-codenum, pos + 1) if self[pos] else (codenum, pos + 1)
        except IndexError:
            raise bitstring.ReadError("Read off end of bitstring trying to read code.")

    def _setbool(self, value: bool | str) -> None:
        # We deliberately don't want to have implicit conversions to bool here.
        # If we did then it would be difficult to deal with the 'False' string.
        # Floats are rejected even when they compare equal to 1 or 0, as for the
        # integer dtypes and tibs's bulk packing.
        if isinstance(value, float):
            raise ValueError(f"Cannot initialise boolean with the float {value!r}.")
        if value in (1, 'True', '1'):
            self._bitstore = ConstBitStore.from_bin('1')
        elif value in (0, 'False', '0'):
            self._bitstore = ConstBitStore.from_bin('0')
        else:
            raise ValueError(f"Cannot initialise boolean with {value}.")

    def _getbool(self) -> bool:
        return self[0]

    def _readbool(self, pos: int, length: int) -> bool:
        return bool(self._bitstore.getindex(pos))

    def _getpad(self) -> None:
        return None

    def _readpad(self, pos: int, length: int) -> None:
        return None

    def _setpad(self, value: None, length: int) -> None:
        if length is None:
            raise ValueError("A length must be specified with a 'pad' token, for example 'pad8'.")
        self._bitstore = ConstBitStore.from_zeros(length)

    def _setbin(self, binstring: str, length: None = None) -> None:
        """Reset the bitstring to the value given in binstring."""
        self._bitstore = helpers.bin2bitstore(binstring)

    def _getbin(self) -> str:
        """Return interpretation as a binary string."""
        return self._bitstore.to_bin()

    def _readbin(self, pos: int, length: int) -> str:
        return self._bitstore.read_bin(pos, length)

    def _setoct(self, octstring: str, length: None = None) -> None:
        """Reset the bitstring to have the value given in octstring."""
        self._bitstore = helpers.oct2bitstore(octstring)

    def _getoct(self) -> str:
        """Return interpretation as an octal string."""
        return self._bitstore.to_oct()

    def _readoct(self, pos: int, length: int) -> str:
        return self._bitstore.read_oct(pos, length)

    def _sethex(self, hexstring: str, length: None = None) -> None:
        """Reset the bitstring to have the value given in hexstring."""
        self._bitstore = helpers.hex2bitstore(hexstring)

    def _gethex(self) -> str:
        """Return the hexadecimal representation as a string.

        Raises an ValueError if the bitstring's length is not a multiple of 4.

        """
        return self._bitstore.to_hex()

    def _readhex(self, pos: int, length: int) -> str:
        return self._bitstore.read_hex(pos, length)

    def _copy(self) -> Self:
        """Create and return a new copy of the Bits (always in memory)."""
        # Note that __copy__ may choose to return self if it's immutable. This method always makes a copy.
        s_copy = object.__new__(self.__class__)
        s_copy._bitstore = self._bitstore._fresh_copy()
        return s_copy

    def _slice(self, start: int, end: int) -> Self:
        """Used internally to get a slice, without error checking."""
        bs = object.__new__(self.__class__)
        bs._bitstore = self._bitstore.getslice(start, end)
        return bs

    def _addright_bitstore(self, bitstore: ConstBitStore | MutableBitStore, /) -> None:
        if isinstance(self._bitstore, ConstBitStore):
            self._bitstore = self._bitstore + bitstore
        else:
            self_bitstore = self._bitstore
            self_bitstore += bitstore

    def _addright(self, bs: Bits, /) -> None:
        """Add a bitstring to the RHS of the current bitstring."""
        self._addright_bitstore(bs._bitstore)

    def _addleft(self, bs: Bits, /) -> None:
        """Prepend a bitstring to the current bitstring."""
        if isinstance(self._bitstore, ConstBitStore):
            self._bitstore = bs._bitstore + self._bitstore
        else:
            self._bitstore.extend_left(bs._bitstore)

    def _insert(self, bs: Bits, pos: int, /) -> None:
        """Insert bs at pos."""
        assert 0 <= pos <= len(self)
        self._bitstore[pos: pos] = bs._bitstore

    def _overwrite(self, bs: Bits, pos: int, /) -> None:
        """Overwrite with bs at pos. bs must not be self - the caller copies it if it is."""
        assert 0 <= pos <= len(self)
        assert bs is not self
        self._bitstore[pos: pos + len(bs)] = bs._bitstore

    def _delete(self, bits: int, pos: int, /) -> None:
        """Delete bits at pos."""
        assert 0 <= pos <= len(self)
        assert pos + bits <= len(self), f"pos={pos}, bits={bits}, len={len(self)}"
        del self._bitstore[pos: pos + bits]

    def _reversebytes(self, start: int, end: int) -> None:
        """Reverse bytes in-place."""
        assert (end - start) % 8 == 0
        self._bitstore.byte_swap(start, end)

    def _invert(self, pos: int, /) -> None:
        """Flip bit at pos 1<->0."""
        assert 0 <= pos < len(self)
        self._bitstore.invert(pos)

    def _ilshift(self, n: int, /) -> Self:
        """Shift bits by n to the left in place. Return self."""
        self._bitstore.__ilshift__(n)
        return self

    def _irshift(self, n: int, /) -> Self:
        """Shift bits by n to the right in place. Return self."""
        self._bitstore.__irshift__(n)
        return self

    def _getbits(self) -> Bits:
        """The bits themselves, always as an immutable Bits - the dtype's return_type.

        Reading it out of a BitArray, as an Array of 'bits' does, would otherwise hand
        back a BitArray, so the element type depended on what was being read from.
        """
        b = object.__new__(Bits)
        b._bitstore = self._bitstore.to_const()
        return b

    def _validate_slice(self, start: int | None, end: int | None) -> tuple[int, int]:
        """Return start and end as absolute bit positions, clamped like standard slice indices.

        Out of range values are clipped rather than raising an error, and if end is
        before start then an empty range at start is returned.
        """
        if start is None and end is None:
            # Very common, and building a slice to ask it for its indices isn't cheap.
            return 0, len(self)
        start, end, _ = slice(start, end).indices(len(self))
        return start, max(start, end)

    def unpack(self, fmt: str | Dtype | list[str | int | Dtype], **kwargs) -> list[int | float | str | Bits | bool | bytes | None]:
        """Interpret the whole bitstring using fmt and return list.

        fmt -- A single string or Dtype, or a list of strings with comma separated
               tokens describing how to interpret the bits in the bitstring. Items
               can also be Dtype objects, or integers for reading a new bitstring
               of the given length.
        kwargs -- A dictionary or keyword-value pairs - the keywords used in the
                  format string will be replaced with their given value.

        Raises ValueError if the format is not understood, and ReadError if
        there aren't enough bits for it. A token without a length uses all
        the bits that the other tokens leave over.

        See the docstring for the module-level 'pack' function for token examples.

        """
        return self._readlist(fmt, 0, **kwargs)[0]

    def _readlist(self, fmt: str | Dtype | list[str | int | Dtype], pos: int, **kwargs) \
            -> tuple[list[int | float | str | Bits | bool | bytes | None], int]:
        if type(fmt) is list and not kwargs:
            # A list of plain strings means the same as them joined, which is cached.
            fmt = utils.joined_fmt(fmt) or fmt
        if type(fmt) is str and not kwargs:
            # Much the most common form, and the parsing is worth doing only once.
            dtypes, dtype_tuple, total_bits = _prepared_fmt(fmt)
            if dtype_tuple is not None:
                # Every dtype is plain and fixed-length, so the whole list reads in one
                # call. A short read falls through and is reported by the general path.
                end = pos + total_bits
                if 0 <= pos and end <= len(self):
                    return list(self._bitstore.to_value_tuple(dtype_tuple, pos, end)), end
            return self._read_dtype_list(dtypes, pos)
        if isinstance(fmt, (str, Dtype)):
            fmt = [fmt]
        # Convert to a flat list of Dtypes
        dtype_list = []
        for f_item in fmt:
            if isinstance(f_item, numbers.Integral):
                dtype_list.append(Dtype('bits', f_item))
            elif isinstance(f_item, Dtype):
                dtype_list.append(f_item)
            else:
                token_list = utils.preprocess_tokens(f_item)
                for t in token_list:
                    try:
                        name, length = utils.parse_name_length_token(t, **kwargs)
                    except ValueError:
                        if not t.isdecimal():
                            raise  # The parser's message names the token.
                        dtype_list.append(Dtype('bits', int(t)))
                    else:
                        dtype_list.append(Dtype(name, length))
        return self._read_dtype_list(dtype_list, pos)

    def _read_dtype_list(self, dtypes: list[Dtype], pos: int) -> tuple[list[int | float | str | Bits | bool | bytes | None], int]:
        has_stretchy_token = False
        bits_after_stretchy_token = 0
        for dtype in dtypes:
            stretchy = dtype.bitlength is None and not dtype.variable_length
            if stretchy:
                if has_stretchy_token:
                    raise ValueError("It's not possible to have more than one 'filler' token.")
                has_stretchy_token = True
            elif has_stretchy_token:
                if dtype.variable_length:
                    raise ValueError(f"It's not possible to parse a variable length token '{dtype}' after a 'filler' token.")
                bits_after_stretchy_token += dtype.bitlength

        # We should have precisely zero or one stretchy token
        vals = []
        for dtype in dtypes:
            stretchy = dtype.bitlength is None and not dtype.variable_length
            if stretchy:
                bits_remaining = len(self) - pos
                # Set length to the remaining bits
                bitlength = max(bits_remaining - bits_after_stretchy_token, 0)
                items, remainder = divmod(bitlength, dtype._bits_per_item)
                if remainder != 0:
                    raise ValueError(
                        f"The '{dtype.name}' type must have a bit length that is a multiple of {dtype._bits_per_item}"
                        f" so cannot be created from the {bitlength} bits that are available for this stretchy token.")
                dtype = Dtype(dtype.name, items)
            if dtype.bitlength is not None:
                val = dtype._read_fn(self, pos)
                pos += dtype.bitlength
            else:
                val, pos = dtype._read_fn(self, pos)
            if val is not None:  # Don't append pad tokens
                vals.append(val)
        return vals, pos

    def find(self, bs: BitsType, /, start: int | None = None, end: int | None = None, *,
             bytealigned: bool = False) -> int | None:
        """Find first occurrence of substring bs.

        Returns the bit position if found, or None if not found.

        bs -- The bitstring to find.
        start -- The bit position to start the search. Defaults to 0.
        end -- The bit position one past the last bit to search.
               Defaults to len(self).
        bytealigned -- If True the bitstring will only be
                       found on byte boundaries.

        start and end are clamped to be within the bitstring, in the same
        way as slice indices.

        Raises ValueError if bs is empty.

        >>> BitArray('0xc3e').find('0b1111')
        6

        """
        bs = Bits._create_from_bitstype(bs)
        if len(bs) == 0:
            raise ValueError("Cannot find an empty bitstring.")
        start, end = self._validate_slice(start, end)
        p = self._find(bs, start, end, bytealigned)
        return p

    def _find(self, bs: Bits, start: int, end: int, bytealigned: bool) -> int | None:
        """Find first occurrence of a binary string."""
        return self._bitstore.find(bs._bitstore, start, end, bytealigned)

    def findall(self, bs: BitsType, /, start: int | None = None, end: int | None = None, count: int | None = None, *,
                bytealigned: bool = False) -> Iterable[int]:
        """Find all occurrences of bs. Return generator of bit positions.

        bs -- The bitstring to find.
        start -- The bit position to start the search. Defaults to 0.
        end -- The bit position one past the last bit to search.
               Defaults to len(self).
        count -- The maximum number of occurrences to find.
        bytealigned -- If True the bitstring will only be found on
                       byte boundaries.

        start and end are clamped to be within the bitstring, in the same
        way as slice indices.

        Raises ValueError if bs is empty.

        Note that all occurrences of bs are found, even if they overlap.

        """
        if count is not None and count < 0:
            raise ValueError("In findall, count must be >= 0.")
        bs = Bits._create_from_bitstype(bs)
        if len(bs) == 0:
            raise ValueError("Cannot find an empty bitstring.")
        start, end = self._validate_slice(start, end)
        return self._findall(bs, start, end, count, bytealigned)

    def _findall(self, bs: Bits, start: int, end: int, count: int | None,
                      bytealigned: bool) -> Iterable[int]:
        if count is None:
            # A single call collecting every position is much faster than pulling
            # them one at a time through the iterator.
            return iter(self._bitstore.findall_list(bs._bitstore, start, end, bytealigned))
        return self._findall_counted(bs, start, end, count, bytealigned)

    def _findall_counted(self, bs: Bits, start: int, end: int, count: int,
                         bytealigned: bool) -> Iterable[int]:
        positions = self._bitstore.findall(bs._bitstore, start, end, bytealigned)
        for _ in range(count):
            try:
                yield next(positions)
            except StopIteration:
                return


    def rfind(self, bs: BitsType, /, start: int | None = None, end: int | None = None, *,
              bytealigned: bool = False) -> int | None:
        """Find final occurrence of substring bs.

        Returns the bit position if found, or None if not found.

        bs -- The bitstring to find.
        start -- The bit position to end the reverse search. Defaults to 0.
        end -- The bit position one past the first bit to reverse search.
               Defaults to len(self).
        bytealigned -- If True the bitstring will only be found on byte
                       boundaries.

        start and end are clamped to be within the bitstring, in the same
        way as slice indices.

        Raises ValueError if bs is empty.

        """
        bs = Bits._create_from_bitstype(bs)
        if len(bs) == 0:
            raise ValueError("Cannot find an empty bitstring.")
        start, end = self._validate_slice(start, end)
        p = self._rfind(bs, start, end, bytealigned)
        return p

    def _rfind(self, bs: Bits, start: int, end: int, bytealigned: bool) -> int | None:
        """Find final occurrence of a binary string."""
        return self._bitstore.rfind(bs._bitstore, start, end, bytealigned)

    def cut(self, bits: int, start: int | None = None, end: int | None = None,
            count: int | None = None) -> Iterator[Bits]:
        """Return bitstring generator by cutting into bits sized chunks.

        bits -- The size in bits of the bitstring chunks to generate.
        start -- The bit position to start the first cut. Defaults to 0.
        end -- The bit position one past the last bit to use in the cut.
               Defaults to len(self).
        count -- If specified then at most count items are generated.
                 Default is to cut as many times as possible.

        start and end are clamped to be within the bitstring, in the same
        way as slice indices.

        """
        start_, end_ = self._validate_slice(start, end)
        if count is not None and count < 0:
            raise ValueError("Cannot cut - count must be >= 0.")
        if bits <= 0:
            raise ValueError("Cannot cut - bits must be > 0.")
        # The work is in a separate generator so that bad arguments raise here, at the
        # call, rather than when iteration starts.
        return self._cut(bits, start_, end_, count)

    def _cut(self, bits: int, start_: int, end_: int, count: int | None) -> Iterator[Bits]:
        # One core call makes the chunks, lazily for an immutable store. A mutable one
        # makes them all when iteration starts, so they're a snapshot of the bits then.
        cls = self.__class__
        store = self._bitstore
        if start_ != 0 or end_ != len(self):
            store = store.getslice(start_, end_)
        for chunk_store in store.chunks(bits, count):
            chunk = object.__new__(cls)
            chunk._bitstore = chunk_store
            yield chunk

    def split(self, delimiter: BitsType, start: int | None = None, end: int | None = None,
              count: int | None = None, *, bytealigned: bool = False) -> Iterable[Bits]:
        """Return bitstring generator by splitting using a delimiter.

        The first item returned is the initial bitstring before the delimiter,
        which may be an empty bitstring.

        delimiter -- The bitstring used as the divider.
        start -- The bit position to start the split. Defaults to 0.
        end -- The bit position one past the last bit to use in the split.
               Defaults to len(self).
        count -- If specified then at most count items are generated.
                 Default is to split as many times as possible.
        bytealigned -- If True splits will only occur on byte boundaries.

        start and end are clamped to be within the bitstring, in the same
        way as slice indices.

        Raises ValueError if the delimiter is empty.

        """
        delimiter = Bits._create_from_bitstype(delimiter)
        if len(delimiter) == 0:
            raise ValueError("split delimiter cannot be empty.")
        start, end = self._validate_slice(start, end)
        if count is not None and count < 0:
            raise ValueError("Cannot split - count must be >= 0.")
        # As for cut(), the work is in a separate generator so that bad arguments raise
        # at the call.
        return self._split(delimiter, start, end, count, bytealigned)

    def _split(self, delimiter: Bits, start: int, end: int, count: int | None,
               bytealigned: bool) -> Iterator[Bits]:
        if count == 0:
            return
        # One find_all call locates every delimiter and one split_at call makes
        # every piece, which beats a Python loop of find() calls by a lot. The pieces
        # are all made when iteration starts, so for a BitArray they're a snapshot.
        cls = self.__class__
        for piece in self._bitstore.split_on(delimiter._bitstore, start, end, count, bytealigned):
            b = object.__new__(cls)
            b._bitstore = piece
            yield b

    def join(self, sequence: Iterable[Any]) -> Self:
        """Return concatenation of bitstrings joined by self.

        sequence -- A sequence of bitstrings.

        """
        def _stores() -> Iterable[ConstBitStore | MutableBitStore]:
            if len(self) == 0:
                # Optimised version that doesn't need to add self between every item
                for item in sequence:
                    # Items are usually bitstrings already, so skip the promotion call.
                    yield item._bitstore if isinstance(item, Bits) else Bits._create_from_bitstype(item)._bitstore
                return

            sequence_iter = iter(sequence)
            try:
                first = Bits._create_from_bitstype(next(sequence_iter))._bitstore
            except StopIteration:
                return
            yield first
            for item in sequence_iter:
                yield self._bitstore
                yield Bits._create_from_bitstype(item)._bitstore

        s = object.__new__(self.__class__)
        if isinstance(self._bitstore, ConstBitStore):
            s._bitstore = ConstBitStore.join(_stores())
        else:
            s._bitstore = MutableBitStore.join(_stores())
        return s

    def to_bools(self) -> list[bool]:
        """Return the bitstring as a list of bools.

        This is much faster than iterating over the bitstring, and is the
        converse of the from_bools() constructor.

        """
        return self._bitstore.to_bools()

    def to_bytes(self) -> bytes:
        """Return the bitstring as bytes, padding with zero bits if needed.

        Up to seven zero bits will be added at the end to byte align.

        """
        return self._bitstore.to_bytes()

    def tobytes(self) -> bytes:
        """Deprecated compatibility alias for :meth:`to_bytes`."""
        return self.to_bytes()

    def to_file(self, f: BinaryIO) -> None:
        """Write the bitstring to a file object, padding with zero bits if needed.

        Up to seven zero bits will be added at the end to byte align.

        """
        # Written in chunks, so the bytes of a huge bitstring aren't all built at once.
        chunk_size = 8 * 100 * 1024 * 1024  # 100 MiB
        for chunk in self.cut(chunk_size):
            f.write(chunk.to_bytes())

    def tofile(self, f: BinaryIO) -> None:
        """Deprecated compatibility alias for :meth:`to_file`."""
        self.to_file(f)

    def startswith(self, prefix: BitsType, start: int | None = None, end: int | None = None) -> bool:
        """Return whether the current bitstring starts with prefix.

        prefix -- The bitstring to search for.
        start -- The bit position to start from. Defaults to 0.
        end -- The bit position to end at. Defaults to len(self).

        start and end are clamped to be within the bitstring, in the same
        way as slice indices.

        """
        prefix = self._create_from_bitstype(prefix)
        if start is None and end is None:
            return self._bitstore.starts_with(prefix._bitstore)
        start, end = self._validate_slice(start, end)
        return self._slice(start, start + len(prefix)) == prefix if end >= start + len(prefix) else False

    def endswith(self, suffix: BitsType, start: int | None = None, end: int | None = None) -> bool:
        """Return whether the current bitstring ends with suffix.

        suffix -- The bitstring to search for.
        start -- The bit position to start from. Defaults to 0.
        end -- The bit position to end at. Defaults to len(self).

        start and end are clamped to be within the bitstring, in the same
        way as slice indices.

        """
        suffix = self._create_from_bitstype(suffix)
        if start is None and end is None:
            return self._bitstore.ends_with(suffix._bitstore)
        start, end = self._validate_slice(start, end)
        return self._slice(end - len(suffix), end) == suffix if start + len(suffix) <= end else False

    def all(self, value: Any, pos: int | Iterable[int] | None = None) -> bool:
        """Return True if one or many bits are all set to bool(value).

        value -- If value is True then checks for bits set to 1, otherwise
                 checks for bits set to 0.
        pos -- Either a single bit position or an iterable of bit positions.
               Negative numbers are treated in the same way as slice indices.
               Defaults to the whole bitstring.

        """
        value = 1 if bool(value) else 0
        if pos is None:
            return self._bitstore.all() if value else not self._bitstore.any()
        if isinstance(pos, numbers.Integral):
            pos = (pos,)
        for p in pos:
            if self._bitstore.getindex(p) != value:
                return False
        return True

    def any(self, value: Any, pos: int | Iterable[int] | None = None) -> bool:
        """Return True if any of one or many bits are set to bool(value).

        value -- If value is True then checks for bits set to 1, otherwise
                 checks for bits set to 0.
        pos -- Either a single bit position or an iterable of bit positions.
               Negative numbers are treated in the same way as slice indices.
               Defaults to the whole bitstring.

        """
        value = 1 if bool(value) else 0
        if pos is None:
            return self._bitstore.any() if value else not self._bitstore.all()
        if isinstance(pos, numbers.Integral):
            pos = (pos,)
        for p in pos:
            if self._bitstore.getindex(p) == value:
                return True
        return False

    def count(self, value: Any) -> int:
        """Return count of total number of either zero or one bits.

        value -- If bool(value) is True then bits set to 1 are counted, otherwise bits set
                 to 0 are counted.

        >>> Bits('0xef').count(1)
        7

        """
        return self._bitstore.count(bool(value))

    @staticmethod
    def _format_bits(bits: Bits, bits_per_group: int, sep: str, dtype: Dtype,
                     colour_start: str, colour_end: str, width: int | None=None) -> tuple[str, int]:
        get_fn = dtype._get_fn
        if dtype.name == 'bytes':  # Special case for bytes to print one character each.
            get_fn = Bits._getbytes_printable
        if dtype.name == 'bool':  # Special case for bool to print '1' or '0' instead of `True` or `False`.
            get_fn = dtype_register.get_dtype('u', bits_per_group)._get_fn
        if bits_per_group == 0:
            x = str(get_fn(bits))
        else:
            # Left-align for fixed width types
            align = '<' if dtype.name in ['bin', 'oct', 'hex', 'bits', 'bytes'] else '>'
            chars_per_group = 0
            if dtype_register[dtype.name].bitlength2chars_fn is not None:
                chars_per_group = dtype_register[dtype.name].bitlength2chars_fn(bits_per_group)
            x = sep.join(f"{str(get_fn(b)): {align}{chars_per_group}}" for b in bits.cut(bits_per_group))

        chars_used = len(x)
        padding_spaces = 0 if width is None else max(width - len(x), 0)
        x = colour_start + x + colour_end
        # Pad final line with spaces to align it
        x += ' ' * padding_spaces
        return x, chars_used

    @staticmethod
    def _chars_per_group(bits_per_group: int, fmt: str | None):
        """How many characters are needed to represent a number of bits with a given format."""
        if fmt is None or dtype_register[fmt].bitlength2chars_fn is None:
            return 0
        return dtype_register[fmt].bitlength2chars_fn(bits_per_group)

    @staticmethod
    def _bits_per_char(fmt: str):
        """How many bits are represented by each character of a given format."""
        if fmt not in ['bin', 'oct', 'hex', 'bytes']:
            raise ValueError(f"The '{fmt}' format can't be used in pp() without a length to group by.")
        return 24 // dtype_register[fmt].bitlength2chars_fn(24)

    def _pp(self, dtype1: Dtype, dtype2: Dtype | None, bits_per_group: int, width: int, sep: str, format_sep: str,
            show_offset: bool, stream: TextIO, offset_factor: int, colour: Colour) -> None:
        """Internal pretty print method."""
        name1 = dtype1.name
        name2 = dtype2.name if dtype2 is not None else None
        if 'pad' in (name1, name2):
            raise ValueError("Can't use 'pad' in pp() as it has no value to show.")
        if dtype1.variable_length:
            raise ValueError(f"Can't use Dtype '{dtype1}' in pp() as it has a variable length.")
        if dtype2 is not None and dtype2.variable_length:
            raise ValueError(f"Can't use Dtype '{dtype2}' in pp() as it has a variable length.")
        offset_width = 0
        offset_sep = ': '
        if show_offset:
            # This could be 1 too large in some circumstances. Slightly recurrent logic needed to fix it...
            offset_width = len(str(len(self))) + len(offset_sep)
        if bits_per_group > 0:
            group_chars1 = Bits._chars_per_group(bits_per_group, name1)
            group_chars2 = Bits._chars_per_group(bits_per_group, name2)
            # The number of characters that get added when we add an extra group (after the first one)
            total_group_chars = group_chars1 + group_chars2 + len(sep) + len(sep) * bool(group_chars2)
            width_excluding_offset_and_final_group = width - offset_width - group_chars1 - group_chars2 - len(
                format_sep) * bool(group_chars2)
            width_excluding_offset_and_final_group = max(width_excluding_offset_and_final_group, 0)
            groups_per_line = 1 + width_excluding_offset_and_final_group // total_group_chars
            max_bits_per_line = groups_per_line * bits_per_group  # Number of bits represented on each line
        else:
            assert bits_per_group == 0  # Don't divide into groups
            width_available = width - offset_width - len(format_sep) * (name2 is not None)
            width_available = max(width_available, 1)
            if name2 is None:
                max_bits_per_line = width_available * Bits._bits_per_char(name1)
            else:
                chars_per_24_bits = dtype_register[name1].bitlength2chars_fn(24) + dtype_register[name2].bitlength2chars_fn(24)
                max_bits_per_line = 24 * (width_available // chars_per_24_bits)
                if max_bits_per_line == 0:
                    max_bits_per_line = 24  # We can't fit into the width asked for. Show something small.
        assert max_bits_per_line > 0

        bitpos = 0
        first_fb_width = second_fb_width = None
        for bits in self.cut(max_bits_per_line):
            offset_str = ''
            if show_offset:
                offset = bitpos // offset_factor
                bitpos += len(bits)
                offset_str = colour.green + f'{offset: >{offset_width - len(offset_sep)}}' + offset_sep + colour.off

            fb1, chars_used = Bits._format_bits(bits, bits_per_group, sep, dtype1, colour.purple, colour.off, first_fb_width)
            if first_fb_width is None:
                first_fb_width = chars_used

            fb2 = ''
            if dtype2 is not None:
                fb2, chars_used = Bits._format_bits(bits, bits_per_group, sep, dtype2, colour.blue, colour.off, second_fb_width)
                if second_fb_width is None:
                    second_fb_width = chars_used
                fb2 = format_sep + fb2

            line_fmt = offset_str + fb1 + fb2 + '\n'
            stream.write(line_fmt)
        return

    @staticmethod
    def _process_pp_tokens(token_list, fmt):
        if len(token_list) not in [1, 2]:
            raise ValueError(
                f"Only one or two tokens can be used in an pp() format - '{fmt}' has {len(token_list)} tokens.")
        has_length_in_fmt = True
        name1, length1 = utils.parse_name_length_token(token_list[0])
        dtype1 = Dtype(name1, length1)
        bits_per_group = dtype1.bitlength
        dtype2 = None

        if len(token_list) == 2:
            name2, length2 = utils.parse_name_length_token(token_list[1])
            dtype2 = Dtype(name2, length2)
            if None not in {dtype1.bitlength, dtype2.bitlength} and dtype1.bitlength != dtype2.bitlength:
                raise ValueError(
                    f"Differing bit lengths of {dtype1.bitlength} and {dtype2.bitlength} in format string '{fmt}'.")
            if bits_per_group is None:
                bits_per_group = dtype2.bitlength

        if bits_per_group is None:
            has_length_in_fmt = False
            if len(token_list) == 1:
                bits_per_group = {'bin': 8, 'hex': 8, 'oct': 12, 'bytes': 32}.get(dtype1.name)
                if bits_per_group is None:
                    raise ValueError(f"No length or default length available for pp() format '{fmt}'.")
            else:
                try:
                    bits_per_group = 2 * Bits._bits_per_char(dtype1.name) * Bits._bits_per_char(dtype2.name)
                except ValueError:
                    raise ValueError(f"Can't find a default bitlength to use for pp() format '{fmt}'.")
                if bits_per_group >= 24:
                    bits_per_group //= 2
        return dtype1, dtype2, bits_per_group, has_length_in_fmt

    def pp(self, fmt: str | None = None, width: int = 120, sep: str = ' ',
           show_offset: bool = True, stream: TextIO | None = None, color: bool | None = None) -> None:
        """Pretty print the bitstring's value.

        fmt -- Printed data format. One or two fixed-length dtypes, such as 'bin', 'oct', 'hex',
              'bytes', 'u' or 'f'. The number of bits represented in each printed group defaults
              to 8 for hex and bin, 12 for oct and 32 for bytes. This can be overridden with an
              explicit length, e.g. 'hex:64'. Use a length of 0 to not split into groups, e.g. `bin:0`.
        width -- Max width of printed lines. Defaults to 120. A single group will always be printed
                 per line even if it exceeds the max width.
        sep -- A separator string to insert between groups. Defaults to a single space.
        show_offset -- If True (the default) shows the bit offset in the first column of each line.
        stream -- A TextIO object with a write() method. Defaults to sys.stdout.
        color -- If True use ANSI colours, if False disable them. Defaults to honouring NO_COLOR.

        >>> s.pp('hex16')
        >>> s.pp('bin, hex', sep='_', show_offset=False)

        """
        if stream is None:
            stream = sys.stdout
        colour = Colour(should_use_color(color))
        if fmt is None:
            fmt = 'bin, hex' if len(self) % 8 == 0 and len(self) >= 8 else 'bin'
        token_list = utils.preprocess_tokens(fmt)
        dtype1, dtype2, bits_per_group, has_length_in_fmt = Bits._process_pp_tokens(token_list, fmt)
        trailing_bit_length = len(self) % bits_per_group if has_length_in_fmt and bits_per_group else 0
        data = self if trailing_bit_length == 0 else self[0: -trailing_bit_length]
        format_sep = " : "  # String to insert on each line between multiple formats
        tidy_fmt = colour.purple + str(dtype1) + colour.off
        if dtype2 is not None:
            tidy_fmt += ', ' + colour.blue + str(dtype2) + colour.off
        output_stream = io.StringIO()
        len_str = colour.green + str(len(self)) + colour.off
        output_stream.write(f"<{self.__class__.__name__}, fmt='{tidy_fmt}', length={len_str} bits> [\n")
        data._pp(dtype1, dtype2, bits_per_group, width, sep, format_sep, show_offset,
                 output_stream, 1, colour)
        output_stream.write("]")
        if trailing_bit_length != 0:
            output_stream.write(" + trailing_bits = " + str(self[-trailing_bit_length:]))
        output_stream.write("\n")
        stream.write(output_stream.getvalue())
        return

    def copy(self) -> Self:
        """Return a copy of the bitstring."""
        # Note that if you want a new copy (different ID), use _copy instead.
        # The copy can return self as it's immutable.
        return self

    @classmethod
    def from_string(cls, s: str, /) -> Self:
        """Create a new bitstring from a formatted string."""
        x = super().__new__(cls)
        x._bitstore = helpers.str_to_bitstore(s)
        return x

    @classmethod
    def fromstring(cls, s: str, /) -> Self:
        """Deprecated compatibility alias for :meth:`from_string`."""
        return cls.from_string(s)

    @classmethod
    def from_dtype(cls, dtype: str | Dtype, value: Any, /) -> Self:
        """Create a new bitstring by packing value according to dtype."""
        x = super().__new__(cls)
        x._bitstore = Dtype(dtype).pack(value)._bitstore
        return x

    @classmethod
    def from_bytes(cls, data: bytes | bytearray | memoryview, /, *,
                   length: int | None = None, offset: int = 0) -> Self:
        """Create a new bitstring from a bytes-like object."""
        x = super().__new__(cls)
        x._setbytes_with_truncation(data, length, offset)
        return x

    @classmethod
    def from_bools(cls, iterable: Iterable[Any], /) -> Self:
        """Create a new bitstring from an iterable of bool-like values."""
        x = super().__new__(cls)
        x._bitstore = ConstBitStore.from_bools(iterable)
        return x

    @classmethod
    def from_zeros(cls, length: int, /) -> Self:
        """Create a new bitstring containing length zero bits."""
        if type(length) is not int:
            length = validated_count(length, "length")
        if length < 0:
            raise ValueError(f"Can't create bitstring of negative length {length}.")
        x = super().__new__(cls)
        x._bitstore = ConstBitStore.from_zeros(length)
        return x

    @classmethod
    def from_ones(cls, length: int, /) -> Self:
        """Create a new bitstring containing length one bits."""
        if type(length) is not int:
            length = validated_count(length, "length")
        if length < 0:
            raise ValueError(f"Can't create bitstring of negative length {length}.")
        x = super().__new__(cls)
        x._bitstore = ConstBitStore.from_ones(length)
        return x

    @classmethod
    def from_joined(cls, sequence: Iterable[BitsType], /) -> Self:
        """Create a new bitstring by concatenating a sequence of bitstrings."""
        sequence_iter = iter(sequence)
        x = super().__new__(cls)
        try:
            first = Bits._create_from_bitstype(next(sequence_iter))._bitstore
        except StopIteration:
            x._bitstore = ConstBitStore.from_zeros(0)
            return x

        def stores() -> Iterable[ConstBitStore | MutableBitStore]:
            yield first
            for item in sequence_iter:
                yield Bits._create_from_bitstype(item)._bitstore

        x._bitstore = ConstBitStore.join(stores())
        return x

    @classmethod
    def from_file(cls, source: str | pathlib.Path | BinaryIO, /, *,
                  length: int | None = None, offset: int = 0) -> Self:
        """Create a new bitstring from a file path or binary file object.

        If a file object is given the bits are taken from its current file
        position onwards, and it must be open on a real file. For in-memory
        streams such as io.BytesIO use from_bytes() instead.
        """
        x = super().__new__(cls)
        x._setfile(source, length, offset)
        return x

    @classmethod
    def from_tibs(cls, tibs: Tibs | Mutibs, /) -> Self:
        """Create a new bitstring from a tibs.Tibs or tibs.Mutibs instance."""
        x = super().__new__(cls)
        x._bitstore = ConstBitStore.from_tibs(tibs)
        return x

    def to_mutable(self) -> bitstring.BitArray:
        """Return a mutable copy of the bitstring as a BitArray."""
        from bitstring.bitarray_ import BitArray

        x = object.__new__(BitArray)
        x._bitstore = self._bitstore._mutable_copy()
        return x

    def to_immutable(self) -> Bits:
        """Return an immutable version of the bitstring as a Bits.

        As Bits is already immutable this can return self, in the same way copy() does.
        BitArray overrides it to return a new Bits.
        """
        return self

    def to_tibs(self) -> Tibs:
        """Return the data as a tibs.Tibs instance."""
        return self._bitstore.to_tibs()


# Types accepted directly by the auto initialiser, so that _initialise can skip the
# checks for the initialiser forms removed in 5.0. Lists and tuples are excluded as
# they still need validating as bit patterns.
_ACCEPTED_AUTO_TYPES = (str, Bits, Tibs, Mutibs, bytes, bytearray, memoryview)


@functools.lru_cache(256)
def _prepared_fmt(fmt: str) -> tuple[tuple[Dtype, ...], Any, int]:
    """Parse a format string into dtypes once, ready for repeated reads.

    Returns the dtypes, a single core dtype covering the whole list (None unless every
    one of them is plain and fixed-length), and the total bit length that covers.
    """
    dtypes = []
    for token in utils.preprocess_tokens(fmt):
        try:
            name, length = utils.parse_name_length_token(token)
        except ValueError:
            if not token.isdecimal():
                raise  # The parser's message names the token.
            dtypes.append(Dtype('bits', int(token)))
        else:
            dtypes.append(Dtype(name, length))
    specs = []
    for dtype in dtypes:
        # Stretchy, variable length and pad tokens have no direct equivalent.
        if dtype._bitlength is None:
            specs = None
            break
        specs.append((dtype._name, dtype._bitlength))
    if not specs:
        return tuple(dtypes), None, 0
    return tuple(dtypes), bitstore.tibs_dtype_tuple_for(tuple(specs)), sum(b for _, b in specs)
