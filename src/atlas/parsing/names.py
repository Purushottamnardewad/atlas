"""Names that come with the language, not with the repository.

A parser drops plain uses of these, and the resolver treats a lookup that
ends at one as "outside the repo" instead of "not found".
"""

import builtins
import io
import types

PYTHON_BUILTINS = frozenset(dir(builtins))


def _names_on(*classes: type) -> frozenset[str]:
    return frozenset(name for cls in classes for name in dir(cls))


# when all we have is a method name, `x.join()` or `x.items()` is far more
# likely a str or a dict than the one class in the repo that also defines it
PYTHON_BUILTIN_METHODS = _names_on(
    str, bytes, bytearray, list, dict, set, frozenset, tuple, int, float,
    io.BufferedReader, io.TextIOWrapper, io.BytesIO, types.GeneratorType, types.CoroutineType,
)  # fmt: skip

# globals of the language, the browser and node, the types TypeScript ships, and
# what vitest and jest put in scope for tests
JS_GLOBALS = frozenset(
    """
    Array ArrayBuffer AsyncGenerator AsyncIterable AsyncIterator Atomics BigInt BigInt64Array
    BigUint64Array Boolean DataView Date Error EvalError FinalizationRegistry Float32Array
    Float64Array Function Generator Infinity Int16Array Int32Array Int8Array Intl Iterable
    Iterator IterableIterator JSON Map Math NaN Number Object Promise PromiseLike Proxy
    RangeError ReferenceError Reflect RegExp Set SharedArrayBuffer String Symbol SyntaxError
    TypeError URIError Uint16Array Uint32Array Uint8Array Uint8ClampedArray WeakMap WeakRef
    WeakSet globalThis undefined arguments eval isFinite isNaN parseFloat parseInt decodeURI
    decodeURIComponent encodeURI encodeURIComponent escape unescape structuredClone
    console window document navigator location history self global process module exports
    require __dirname __filename Buffer setTimeout clearTimeout setInterval clearInterval
    setImmediate clearImmediate queueMicrotask requestAnimationFrame cancelAnimationFrame
    requestIdleCallback fetch alert confirm prompt atob btoa crypto performance localStorage
    sessionStorage indexedDB caches screen
    AbortController AbortSignal Blob BroadcastChannel ByteLengthQueuingStrategy Crypto
    CryptoKey CustomEvent DOMException DOMParser Document DocumentFragment Element Event
    EventSource EventTarget File FileList FileReader FormData Headers HTMLElement
    HTMLAnchorElement HTMLButtonElement HTMLCanvasElement HTMLDivElement HTMLFormElement
    HTMLImageElement HTMLInputElement HTMLSelectElement HTMLTextAreaElement HTMLVideoElement
    Image IntersectionObserver KeyboardEvent MessageChannel MessageEvent MessagePort
    MouseEvent MutationObserver Node NodeList Notification PointerEvent ReadableStream
    ReadableStreamDefaultReader Request RequestInit Response ResponseInit ResizeObserver
    Storage SVGElement SubtleCrypto Text TextDecoder TextDecoderStream TextEncoder
    TextEncoderStream TouchEvent TransformStream URL URLSearchParams WebSocket Worker
    WritableStream XMLHttpRequest BodyInit HeadersInit BufferSource
    Awaited Capitalize ConstructorParameters Exclude Extract InstanceType Lowercase NoInfer
    NonNullable Omit OmitThisParameter Parameters Partial Pick Readonly ReadonlyArray
    ReadonlyMap ReadonlySet Record Required ReturnType ThisParameterType ThisType
    TemplateStringsArray Uncapitalize Uppercase PropertyKey PropertyDescriptor
    JSX React NodeJS Bun Deno
    describe it test expect beforeEach afterEach beforeAll afterAll vi jest suite
    """.split()  # noqa: SIM905
)

# the JS counterpart of PYTHON_BUILTIN_METHODS: arrays, strings, promises,
# maps and the DOM answer to these far more often than anything in a repo does
JS_BUILTIN_METHODS = frozenset(
    """
    at concat copyWithin entries every fill filter find findIndex findLast findLastIndex
    flat flatMap forEach includes indexOf join keys lastIndexOf map pop push reduce
    reduceRight reverse shift slice some sort splice toReversed toSorted toSpliced unshift
    values with length
    charAt charCodeAt codePointAt endsWith localeCompare match matchAll normalize padEnd
    padStart repeat replace replaceAll search split startsWith substring substr toLowerCase
    toUpperCase toLocaleLowerCase toLocaleUpperCase trim trimEnd trimStart
    toString toLocaleString valueOf hasOwnProperty isPrototypeOf propertyIsEnumerable
    toFixed toPrecision toExponential toJSON toISOString getTime
    then catch finally
    get set has delete clear add size
    apply bind call
    test exec
    next return throw
    log warn error info debug trace assert table group groupEnd time timeEnd
    addEventListener removeEventListener dispatchEvent preventDefault stopPropagation
    stopImmediatePropagation querySelector querySelectorAll getElementById
    getElementsByClassName getElementsByTagName appendChild removeChild insertBefore
    replaceChild cloneNode contains closest matches getAttribute setAttribute removeAttribute
    hasAttribute getBoundingClientRect focus blur click scrollIntoView scrollTo remove
    append prepend before after
    json text blob arrayBuffer formData clone abort
    getItem setItem removeItem
    stringify parse
    on off once emit
    write end read pipe close open send
    """.split()  # noqa: SIM905
)
