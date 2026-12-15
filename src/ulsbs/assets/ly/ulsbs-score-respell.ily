% SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
% SPDX-License-Identifier: GPL-3.0-or-later
% Generated scores only: simplify unprintable pitches after exact transposition.
% Covered by assets/lilypond-score-cache-assets.json. After review, run:
% PYTHONPATH=src python3 -m ulsbs.lilypond_score_cache --rewrite

#(define (ulsbs-score-simple-pitch pitch signature)
   (if (<= (abs (ly:pitch-alteration pitch)) 1/2)
       pitch
       (let* ((tones (ly:pitch-tones pitch))
              (octave (floor (/ tones 6)))
              (candidates
               (filter-map
                (lambda (letter)
                  (let* ((natural (ly:make-pitch octave letter 0))
                         (distance (- tones (ly:pitch-tones natural)))
                         (octave-shift (floor (/ (+ distance 3) 6)))
                         (alteration (- distance (* octave-shift 6))))
                    (and (<= (abs alteration) 1/2)
                         (ly:make-pitch (+ octave octave-shift) letter alteration))))
                '(0 1 2 3 4 5 6))))
         (or (find (lambda (p) (zero? (ly:pitch-alteration p))) candidates)
             (find (lambda (p) (if (< signature 0)
                                  (negative? (ly:pitch-alteration p))
                                  (positive? (ly:pitch-alteration p)))) candidates)
             (car candidates)))))

ulsbsScoreRespell =
#(define-music-function (signature music) (integer? ly:music?)
   (music-map
    (lambda (event)
      (when (any (lambda (entry) (> (abs (cdr entry)) 1/2))
                 (ly:music-property event 'pitch-alist '()))
        (ly:music-warning event "ULSBS-SIGNATURE-DOUBLE-ACCIDENTAL"))
      (let ((pitch (ly:music-property event 'pitch)))
        (when (ly:pitch? pitch)
          (set! (ly:music-property event 'pitch)
                (ulsbs-score-simple-pitch pitch signature))))
      event)
    music))

% Chord classification needs the exact diatonic intervals, even when a root
% or slash bass needs respelling. Simplify only the pitches sent to the namers.
ulsbsScoreChordNames =
#(define-music-function (signature music) (integer? ly:music?)
   (make-music
    'SequentialMusic 'elements
    (list
     (make-music 'ApplyContext 'procedure
                 (lambda (context)
                   (let* ((root (ly:context-property context 'chordRootNamer))
                          (note (ly:context-property context 'chordNoteNamer))
                          (respell (lambda (namer)
                                     (lambda (pitch lowercase?)
                                       (namer (ulsbs-score-simple-pitch pitch signature) lowercase?)))))
                     (ly:context-set-property! context 'chordRootNamer (respell root))
                     (when (procedure? note)
                       (ly:context-set-property! context 'chordNoteNamer (respell note))))))
     music)))
