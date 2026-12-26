* ngspice smoke test — coherent ADC track-and-hold nonlinearity FFT (PDK-independent)
* fs = 10 MHz (Ts = 100 ns), N = 256 samples, odd prime M = 17 -> fin = 664062.5 Hz.
* Weak cubic distortion (alpha3 = 0.002) at A = 0.8 V gives analytical HD3 ~ -69.9 dBc.
* Exercises wrap-ngspice.sh -> tools/ams_converter.py fft.

Vin in 0 SIN(0 0.8 664062.5)
Bnl nl 0 V = v(in) - 0.002 * v(in) * v(in) * v(in)
Raa nl out 100
Caa out 0 5p

.options reltol=1e-6 abstol=1e-12 method=gear
.control
  set wr_singlescale
  tran 100n 26.6u 1u 2n
  linearize v(out)
  wrdata adc_samples.txt v(out)
  meas tran vout_pp PP v(out) from=1u to=26u
  print vout_pp
.endc
.end
