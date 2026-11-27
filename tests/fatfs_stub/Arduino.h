#pragma once
#include <stdint.h>

#define LOW 0
#define HIGH 1
#define INPUT 0
#define OUTPUT 1
#define PIN_PC3 3

unsigned long millis();
void pinMode(int, int);
void digitalWrite(int, int);
