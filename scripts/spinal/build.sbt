val bundleRoot = file("../..").getCanonicalFile
val platform = sys.env.getOrElse("ASCON_PLATFORM",
  sys.error("ASCON_PLATFORM must be fpga or asic; use scripts/spinal/generate.sh"))
val targetRoot = if (Set("fpga", "asic")(platform)) bundleRoot / platform
  else sys.error("ASCON_PLATFORM must be fpga or asic")
val buildRoot = sys.env.get("ASCON_BUNDLE_BUILD_ROOT")
  .map(path => file(path).getCanonicalFile)
  .getOrElse(bundleRoot / "build")

ThisBuild / organization := "rsrs-cep"
ThisBuild / version := "0.1.0"
ThisBuild / scalaVersion := "2.12.18"

val spinalVersion = "1.13.0"
lazy val root = (project in file(".")).settings(
  name := "rsrs-cep-spinal",
  target := buildRoot / platform / "scala-target",
  Compile / unmanagedSourceDirectories += targetRoot / "rtl" / "spinal",
  Compile / unmanagedSourceDirectories += bundleRoot / "scripts" / "spinal" / "vexriscv",
  libraryDependencies ++= Seq(
    "com.github.spinalhdl" %% "spinalhdl-core" % spinalVersion,
    "com.github.spinalhdl" %% "spinalhdl-lib" % spinalVersion,
    compilerPlugin("com.github.spinalhdl" %% "spinalhdl-idsl-plugin" % spinalVersion),
    "org.yaml" % "snakeyaml" % "1.8"
  ),
  Compile / run / fork := true,
  Compile / run / baseDirectory := targetRoot,
  Compile / run / javaOptions ++= Seq("-Xms128m", "-Xmx2g", "-XX:ActiveProcessorCount=4")
)
