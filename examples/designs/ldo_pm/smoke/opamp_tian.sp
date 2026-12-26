* ngspice smoke test — two-stage Miller-compensated error-amp with Tian loop probe (PDK-independent)
* Exercises a genuinely bidirectional feedback loop (Miller Cc/Rz + resistive divider Rf1/Rf2)
* through wrap-ngspice.sh -> tools/ams_stability.py -> stage-done.py --evidence.
* Expected loop metrics: DC gain ~ 59.6 dB, UGF ~ 7.5-8.0 MHz, PM ~ 70-76 deg.

Vref ref 0 DC 0.6

* Stage 1 (inverting transconductance from (ref - fb_in) to n1: A1 = -gm1*R1 = -100)
G1 n1 0 ref fb_in 200u
R1 n1 0 500k
C1 n1 0 100f

* Stage 2 (inverting output stage: A2 = -gm2*R2 = -20) with Miller Cc + nulling Rz = 1/gm2
G2 vout 0 n1 0 2m
R2 vout 0 10k
CL vout 0 10p
Rz n1 n_cc 500
Cc n_cc vout 2p

* Bidirectional Tian loop-gain probe (Tian et al., IEEE C&D 2001)
.param tian_v=1 tian_i=0
.subckt tian_probe x y
Vi y_int x dc 0 ac {tian_v}
Vy y_int y dc 0
Ii 0 y_int dc 0 ac {tian_i}
.ends tian_probe

Xprobe vout fb_top tian_probe

* Resistive feedback divider (beta = 0.5, loads vout with 200k)
Rf1 fb_top fb_in 100k
Rf2 fb_in 0 100k

.control
  set wr_vecnames
  option numdgt=7

  * Run 1: Voltage injection (Vi = 1, Ii = 0)
  alter @v.xprobe.vi[acmag] = 1
  alter @i.xprobe.ii[acmag] = 0
  ac dec 25 10 1G
  wrdata tian_v.txt v(fb_top) i(v.xprobe.vy)

  * Run 2: Current injection (Vi = 0, Ii = 1)
  alter @v.xprobe.vi[acmag] = 0
  alter @i.xprobe.ii[acmag] = 1
  ac dec 25 10 1G
  wrdata tian_i.txt v(fb_top) i(v.xprobe.vy)

  * Also compute scalar Tian DC gain, UGF, and PM inside ngspice for wrap-ngspice.sh summary
  let vy1 = ac1.v(fb_top)
  let iy1 = ac1.i(v.xprobe.vy)
  let vy2 = ac2.v(fb_top)
  let iy2 = ac2.i(v.xprobe.vy)
  let tloop = 1 / (vy1 + iy2 - 2 * (vy1 * iy2 - vy2 * iy1)) - 1
  let tmag_db = db(tloop)
  let tph_deg = cph(tloop) * 180 / pi
  let dc_gain_db = tmag_db[0]
  meas ac gbw_hz when tmag_db=0 fall=1
  meas ac ph_ugf find tph_deg when tmag_db=0 fall=1
  let phase_margin_deg = 180 + ph_ugf
  print dc_gain_db
  print phase_margin_deg
.endc
.end
