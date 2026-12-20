const std = @import("std");

// holotheca-spec: headers + schemas only. The "build" is a compile-time
// assertion suite: it fails if the ABI header drifts (struct sizes, offsets,
// enum values, ABI constant). No runtime dependency on any other repo.
// Self-test: `zig build test`.
pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const optimize = b.standardOptimizeOption(.{});

    const module = b.createModule(.{
        .target = target,
        .optimize = optimize,
        .link_libc = true,
    });
    module.addIncludePath(b.path("include"));
    module.addCSourceFiles(.{
        .root = b.path("tests"),
        .files = &.{"test_abi.c"},
        .flags = &.{ "-fno-sanitize=all", "-std=c11" },
    });

    const exe = b.addExecutable(.{
        .name = "spec-abi-assertions",
        .root_module = module,
    });

    const run = b.addRunArtifact(exe);
    const test_step = b.step("test", "Compile-time ABI assertions");
    test_step.dependOn(&run.step);
}
