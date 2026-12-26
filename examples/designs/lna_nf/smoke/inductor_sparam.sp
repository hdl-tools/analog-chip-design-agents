* ngspice smoke test — 2-port on-chip spiral inductor S-parameter extraction (PDK-independent)
* Series L = 2 nH, Rs = 3 Ohm, parallel winding Cp = 0.5 pF, substrate Csub = 50 fF/port.
* Expected differential L ~ 2.0 nH, SRF ~ 4.91 GHz, passive, reciprocal, unconditionally stable.
* Exercises wrap-ngspice.sh -> Touchstone .s2p -> tools/rf_sparam.py --inductor.

V1 src1 0 dc 0 ac 2
R1 src1 p1 50
V2 src2 0 dc 0 ac 0
R2 src2 p2 50

* Lossy spiral inductor pi-model (with finite silicon substrate resistance)
Rs p1 n_ind 3.0
Ls n_ind p2 2n
Cp p1 p2 0.5p
Csub1 p1 n_sub1 50f
Rsub1 n_sub1 0 100
Csub2 p2 n_sub2 50f
Rsub2 n_sub2 0 100

.control
  set wr_singlescale
  option numdgt=8

  * Port 1 driven (V1 = 2V behind 50 Ohm -> a1 = 1/sqrt(50))
  alter @v1[acmag] = 2
  alter @v2[acmag] = 0
  ac lin 40 0.25G 10G

  * Port 2 driven
  alter @v1[acmag] = 0
  alter @v2[acmag] = 2
  ac lin 40 0.25G 10G

  let s11 = ac1.v(p1) - 1
  let s21 = ac1.v(p2)
  let s12 = ac2.v(p1)
  let s22 = ac2.v(p2) - 1
  wrdata inductor_s2p_ri.txt s11 s21 s12 s22

  let s21_lf_mag = mag(s21[0])
  print s21_lf_mag
.endc
.end
