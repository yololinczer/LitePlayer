#![forbid(unsafe_code)]

use crate::ffi;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LibraryVersion {
    pub major: u32,
    pub minor: u32,
    pub micro: u32,
}

impl LibraryVersion {
    pub(crate) fn unpack(value: u32) -> Self {
        Self {
            major: value >> 16,
            minor: (value >> 8) & 255,
            micro: value & 255,
        }
    }

    /// FFmpeg keeps each library's ABI backward compatible within one major
    /// version. A runtime library with the build headers' major version and
    /// an equal or newer minor.micro provides every symbol and struct layout
    /// the binding was generated against. A different major, or an older
    /// minor.micro that may lack them, is incompatible.
    pub fn runtime_compatible_with(self, header: Self) -> bool {
        self.major == header.major && (self.minor, self.micro) >= (header.minor, header.micro)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LinkedVersions {
    pub avformat: LibraryVersion,
    pub avcodec: LibraryVersion,
    pub avutil: LibraryVersion,
    pub swresample: LibraryVersion,
}

impl LinkedVersions {
    /// Every loaded library is ABI-compatible with its build header.
    pub fn runtime_compatible_with(&self, header: &Self) -> bool {
        self.avformat.runtime_compatible_with(header.avformat)
            && self.avcodec.runtime_compatible_with(header.avcodec)
            && self.avutil.runtime_compatible_with(header.avutil)
            && self.swresample.runtime_compatible_with(header.swresample)
    }
}

/// Actual libraries loaded into the current process, rather than CLI versions.
pub fn linked_versions() -> LinkedVersions {
    ffi::linked_versions()
}

/// Versions of the installed headers used by the generated binding.
pub fn header_versions() -> LinkedVersions {
    ffi::header_versions()
}

pub(crate) fn ensure_compatible() -> Result<(), crate::FfmpegError> {
    if linked_versions().runtime_compatible_with(&header_versions()) {
        Ok(())
    } else {
        Err(crate::FfmpegError::HeaderRuntimeMismatch)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const fn v(major: u32, minor: u32, micro: u32) -> LibraryVersion {
        LibraryVersion {
            major,
            minor,
            micro,
        }
    }

    const HEADER: LibraryVersion = v(63, 3, 100);

    #[test]
    fn same_version_is_compatible() {
        assert!(HEADER.runtime_compatible_with(HEADER));
    }

    #[test]
    fn newer_micro_or_minor_within_the_major_is_compatible() {
        assert!(v(63, 3, 101).runtime_compatible_with(HEADER));
        assert!(v(63, 4, 100).runtime_compatible_with(HEADER));
        // Numeric, not textual: minor 10 is newer than minor 3.
        assert!(v(63, 10, 0).runtime_compatible_with(HEADER));
    }

    #[test]
    fn older_minor_or_micro_is_incompatible() {
        assert!(!v(63, 2, 100).runtime_compatible_with(HEADER));
        assert!(!v(63, 2, 255).runtime_compatible_with(HEADER));
        assert!(!v(63, 3, 99).runtime_compatible_with(HEADER));
    }

    #[test]
    fn other_major_is_incompatible() {
        assert!(!v(62, 3, 100).runtime_compatible_with(HEADER));
        assert!(!v(64, 0, 100).runtime_compatible_with(HEADER));
        assert!(!v(62, 99, 255).runtime_compatible_with(HEADER));
    }

    #[test]
    fn one_incompatible_library_rejects_the_set() {
        let header = LinkedVersions {
            avformat: HEADER,
            avcodec: HEADER,
            avutil: v(61, 1, 100),
            swresample: v(7, 6, 100),
        };
        let newer = LinkedVersions {
            avformat: v(63, 3, 101),
            avcodec: v(63, 4, 100),
            avutil: v(61, 1, 101),
            swresample: v(7, 6, 101),
        };
        assert!(header.runtime_compatible_with(&header));
        assert!(newer.runtime_compatible_with(&header));
        for older in [
            LinkedVersions {
                avformat: v(63, 2, 100),
                ..header
            },
            LinkedVersions {
                avcodec: v(64, 0, 100),
                ..header
            },
            LinkedVersions {
                avutil: v(61, 0, 100),
                ..header
            },
            LinkedVersions {
                swresample: v(6, 6, 100),
                ..header
            },
        ] {
            assert!(!older.runtime_compatible_with(&header));
        }
    }

    #[test]
    fn unpack_uses_ffmpeg_component_layout() {
        assert_eq!(
            LibraryVersion::unpack((63 << 16) | (3 << 8) | 100),
            v(63, 3, 100)
        );
    }
}
